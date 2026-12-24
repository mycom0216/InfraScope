// 사용자가 인쇄 대화상자를 열 때만 브라우저의 PDF 저장 기능을 이용한다.
document.getElementById('print').addEventListener('click', () => window.print());
