package app.auth;

/** Authenticates users for the login screen. */
public class UserService {
    public boolean verifyUser(String userId, String token) {
        return userId != null && TokenStore.isValid(token);
    }
}
