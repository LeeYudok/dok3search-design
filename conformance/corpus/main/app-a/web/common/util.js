// app-a shared utilities.
function formatAccountNo(no) {
  return String(no).replace(/(\d{3})(\d{2})/, '$1-$2-');
}
