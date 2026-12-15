// Login screen controller (service id AB_LOGIN).
function onLoginClick(form) {
  return userService.verifyUser(form.userId, form.token);
}
