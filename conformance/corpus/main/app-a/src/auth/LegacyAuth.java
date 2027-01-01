package app.auth;

/** Legacy helpers kept for migration. Prefix and suffix variants only. */
public class LegacyAuth {
    public boolean preVerifyUser(String userId) {
        return userId != null;
    }

    public boolean verifyUserBackup(String userId) {
        return preVerifyUser(userId);
    }
}
