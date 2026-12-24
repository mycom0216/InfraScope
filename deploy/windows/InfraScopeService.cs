// Windows SCM과 Python의 /ready 상태를 연결한다. 별도 셸이나 외부 서비스 도구가 필요 없다.
// .NET Framework 4.x 기본 컴파일러에서 빌드할 수 있게 C# 5 문법만 사용한다.
using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.ServiceProcess;
using System.Threading;

internal sealed class InfraScopeService : ServiceBase
{
    private readonly string root;
    private readonly string state;
    private readonly string config;
    private readonly ManualResetEvent firstReady = new ManualResetEvent(false);
    private Process child;
    private long heartbeat;
    private int stopping;

    // 서비스 전용 Job에 래퍼 프로세스를 먼저 연결한다. 가상환경이 새 Python
    // 프로세스를 만들더라도 자식과 하위 자식이 같은 수명 범위를 갖도록 한다.
    // 이 핸들은 상속하지 않으며 래퍼가 종료될 때 운영체제가 마지막 핸들을 닫는다.
    private static IntPtr job;
    [StructLayout(LayoutKind.Sequential)]
    internal struct Limits
    {
        public long processTime, jobTime;
        public uint flags;
        public UIntPtr minWork, maxWork;
        public uint active;
        public UIntPtr affinity;
        public uint priority, schedule;
    }
    [StructLayout(LayoutKind.Sequential)]
    internal struct ExtendedLimits
    {
        public Limits basic;
        public ulong reads, writes, other, readBytes, writeBytes, otherBytes;
        public UIntPtr processMemory, jobMemory, peakProcess, peakJob;
    }
    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern IntPtr CreateJobObject(IntPtr attrs, string name);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetInformationJobObject(IntPtr handle, int type, ref ExtendedLimits limits, uint size);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool AssignProcessToJobObject(IntPtr handle, IntPtr process);

    private static void CreateGroup()
    {
        job = CreateJobObject(IntPtr.Zero, null);
        var limits = new ExtendedLimits();
        limits.basic.flags = 0x2000; // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if (job == IntPtr.Zero || !SetInformationJobObject(job, 9, ref limits, (uint)Marshal.SizeOf(limits))
            || !AssignProcessToJobObject(job, Process.GetCurrentProcess().Handle))
            throw new InvalidOperationException("Cannot manage the service process group.");
    }

    private InfraScopeService(string[] paths)
    {
        ServiceName = "InfraScope";
        CanStop = true;
        CanShutdown = true;
        root = Path.GetFullPath(paths[0]);
        state = Path.GetFullPath(paths[1]);
        config = Path.GetFullPath(paths[2]);
    }

    private static string Quoted(string path)
    {
        // 디렉터리 루트와 따옴표를 거부한다. 끝의 역슬래시가 닫는 따옴표를 이스케이프하지 않게 한다.
        if (path.IndexOf('"') >= 0 || path.EndsWith("\\") || path.EndsWith("/"))
            throw new ArgumentException("A fixed directory or file path is required.");
        return "\"" + path + "\"";
    }

    private void StartWorker()
    {
        CreateGroup();
        // 실행기와 Python은 설치 폴더에 고정한다. 시스템 PATH의 동명 파일을 사용하지 않는다.
        var python = Path.Combine(root, @".venv\Scripts\python.exe");
        var tool = Path.Combine(root, @"tools\watchdog.py");
        var args = "-B -X utf8 " + Quoted(tool) + " --windows --state-dir " + Quoted(state)
                 + " --config-dir " + Quoted(config);
        child = new Process();
        child.StartInfo = new ProcessStartInfo(python, args) {
            UseShellExecute = false, WorkingDirectory = root, CreateNoWindow = true,
            RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true
        };
        child.OutputDataReceived += delegate(object sender, DataReceivedEventArgs ev) {
            // 로그 본문을 이벤트 로그에 그대로 복사하지 않는다. 고정된 준비 신호만 사용한다.
            if (ev.Data == "INFRASCOPE_READY") {
                Interlocked.Exchange(ref heartbeat, Stopwatch.GetTimestamp());
                firstReady.Set();
            }
        };
        child.ErrorDataReceived += delegate { /* 파이프가 가득 차지 않도록 읽고 원문은 폐기한다. */ };
        if (!child.Start()) throw new InvalidOperationException("Service worker was not started.");
        child.BeginOutputReadLine();
        child.BeginErrorReadLine();
        var wait = Stopwatch.StartNew();
        while (!firstReady.WaitOne(250)) {
            if (child.HasExited || wait.Elapsed.TotalSeconds >= 70)
                throw new InvalidOperationException("InfraScope did not report readiness.");
        }
    }

    protected override void OnStart(string[] ignored)
    {
        // 서비스 시작 매개변수로 임의의 소스나 인수를 주입할 수 없다.
        RequestAdditionalTime(85000);
        StartWorker();
        new Thread(Observe) { IsBackground = true }.Start();
    }

    private void Observe()
    {
        while (Interlocked.CompareExchange(ref stopping, 0, 0) == 0) {
            bool exited = child.WaitForExit(2000);
            double elapsed = (Stopwatch.GetTimestamp() - Interlocked.Read(ref heartbeat)) / (double)Stopwatch.Frequency;
            if (!exited && elapsed < 90) continue;
            // 정상 중지와 경합하면 SCM의 명시적 중지 요청을 우선한다.
            if (Interlocked.Exchange(ref stopping, 1) != 0) return;
            if (!exited) RequestStop();
            // 비정상 종료 시에만 SCM에 설정한 복구 정책을 적용한다.
            Environment.Exit(1);
        }
    }

    private void RequestStop()
    {
        if (child == null || child.HasExited) return;
        // 먼저 앱이 스레드와 DB를 정리하도록 한다. 회신이 없을 때만 프로세스 종료 시
        // OS의 Job 정리 규칙이 남은 자식에게 적용된다.
        try { child.StandardInput.WriteLine("STOP"); child.StandardInput.Flush(); }
        catch (IOException) { /* 이미 파이프가 닫혔다면 프로세스 종료만 대기한다. */ }
        child.WaitForExit(30000);
    }

    protected override void OnStop()
    {
        if (Interlocked.Exchange(ref stopping, 1) == 0) {
            RequestAdditionalTime(35000);
            RequestStop();
        }
    }

    protected override void OnShutdown()
    {
        if (Interlocked.Exchange(ref stopping, 1) == 0) RequestStop();
    }

    private static int Main(string[] args)
    {
        // --check는 서비스 등록·프로세스 실행 없이 런타임의 구조체 배치만 확인한다.
        if (args.Length == 1 && args[0] == "--check")
            return Marshal.SizeOf(typeof(ExtendedLimits)) == (IntPtr.Size == 8 ? 144 : 112) ? 0 : 1;
        if (args.Length != 3) return 2;
        ServiceBase.Run(new InfraScopeService(args));
        return 0;
    }
}
