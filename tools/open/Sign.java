import com.android.apksig.ApkSigner;
import com.android.apksig.ApkVerifier;
import java.io.File;
import java.io.FileInputStream;
import java.security.KeyStore;
import java.security.PrivateKey;
import java.security.cert.X509Certificate;
import java.util.List;

class Sign {
    public static void main(String[] args) throws Exception {
        var store = KeyStore.getInstance(KeyStore.getDefaultType());
        var secret = "android".toCharArray();
        try (var stream = new FileInputStream(new File(System.getProperty("user.home"), ".android/debug.keystore"))) {
            store.load(stream, secret);
        }
        var cert = (X509Certificate) store.getCertificate("androiddebugkey");
        var key = (PrivateKey) store.getKey("androiddebugkey", secret);
        var signer = new ApkSigner.SignerConfig.Builder("androiddebugkey", key, List.of(cert)).build();
        var output = new File(args[1]);
        new ApkSigner.Builder(List.of(signer)).setInputApk(new File(args[0])).setOutputApk(output)
            .setV1SigningEnabled(false).setV2SigningEnabled(true).setV3SigningEnabled(false)
            .setMinSdkVersion(29).build().sign();
        var result = new ApkVerifier.Builder(output).build().verify();
        if (!result.isVerified() || !result.isVerifiedUsingV2Scheme()) throw new Exception(result.getErrors().toString());
        System.out.println("APK v2 debug signature verified");
    }
}
