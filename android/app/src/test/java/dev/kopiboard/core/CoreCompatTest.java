package dev.kopiboard.core;

import static org.junit.Assert.assertArrayEquals;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Base64;
import java.util.List;
import java.util.Properties;

import org.junit.Test;

/**
 * The phone and the desktop must agree byte-for-byte. Every expected value here was produced by
 * the Python implementation (PyNaCl/libsodium), so a pass means the Android build interoperates.
 */
public class CoreCompatTest {

    private static Properties vectors() throws Exception {
        Properties p = new Properties();
        try (InputStream in = CoreCompatTest.class.getClassLoader().getResourceAsStream("vectors.properties")) {
            p.load(in);
        }
        return p;
    }

    @Test
    public void secretboxMatchesLibsodium() throws Exception {
        Properties v = vectors();
        byte[] key = Crypto.unhex(v.getProperty("key"));
        for (int i = 0; v.getProperty("seal." + i + ".out") != null; i++) {
            byte[] nonce = Crypto.unhex(v.getProperty("seal." + i + ".nonce"));
            byte[] pt = Crypto.unhex(v.getProperty("seal." + i + ".pt"));
            byte[] expected = Crypto.unhex(v.getProperty("seal." + i + ".out"));
            assertArrayEquals("seal vector " + i, expected, Crypto.seal(key, nonce, pt));
            assertArrayEquals("open vector " + i, pt, Crypto.open(key, expected));
        }
    }

    @Test
    public void tamperedOrWrongKeyRejected() throws Exception {
        byte[] key = Crypto.unhex(vectors().getProperty("key"));
        byte[] sealed = Crypto.seal(key, "hi".getBytes(StandardCharsets.UTF_8));
        sealed[sealed.length - 1] ^= 1;
        try {
            Crypto.open(key, sealed);
            fail("tampered message accepted");
        } catch (SecurityException expected) { }
        byte[] other = Crypto.seal(Crypto.randomBytes(32), "hi".getBytes(StandardCharsets.UTF_8));
        try {
            Crypto.open(key, other);
            fail("wrong key accepted");
        } catch (SecurityException expected) { }
    }

    @Test
    public void derivationsMatchPython() throws Exception {
        Properties v = vectors();
        byte[] key = Crypto.unhex(v.getProperty("key"));
        assertEquals(v.getProperty("relay_token"), Crypto.relayToken(key));
        assertEquals(v.getProperty("lan_key"), Crypto.hex(Crypto.lanAuthKey(key)));
        assertEquals(v.getProperty("group_tag"), Crypto.groupTag(key));
        String n1 = "n1".repeat(16), n2 = "n2".repeat(16);
        assertEquals(v.getProperty("lan_mac.client"), Crypto.lanMac(Crypto.lanAuthKey(key), "client", n1, n2, "dev123"));
    }

    @Test
    public void pairingCodesFromDesktopDecode() throws Exception {
        Properties v = vectors();
        byte[] key = Crypto.unhex(v.getProperty("key"));
        PairingCode withRelay = PairingCode.decode(v.getProperty("pairing.relay"));
        assertEquals("wss://relay.example.com/x", withRelay.relayUrl);
        assertArrayEquals(key, withRelay.key);
        PairingCode nearby = PairingCode.decode("  " + v.getProperty("pairing.nearby") + "\n");
        assertEquals("", nearby.relayUrl);
        assertArrayEquals(key, nearby.key);
        assertTrue(nearby.hosts.isEmpty());
        String legacy = v.getProperty("pairing.nearby").replace("kopiboard1:", "clipmind1:");
        assertArrayEquals(key, PairingCode.decode(legacy).key);
        PairingCode withHosts = PairingCode.decode(v.getProperty("pairing.hosts"));
        assertArrayEquals(key, withHosts.key);
        assertEquals(java.util.Arrays.asList("192.168.0.10:8766", "100.101.42.7:8766"), withHosts.hosts);
        try {
            PairingCode.decode("hello");
            fail("garbage accepted");
        } catch (IllegalArgumentException expected) { }
    }

    @Test
    public void secretGuardAgreesWithPython() throws Exception {
        List<String> disagreements = new ArrayList<>();
        int n = 0;
        try (BufferedReader r = new BufferedReader(new InputStreamReader(
                CoreCompatTest.class.getClassLoader().getResourceAsStream("secrets.tsv"), StandardCharsets.UTF_8))) {
            String line;
            while ((line = r.readLine()) != null) {
                String[] parts = line.split("\t");
                boolean expected = parts[0].equals("1");
                String text = new String(Base64.getDecoder().decode(parts[1]), StandardCharsets.UTF_8);
                n++;
                if (SecretGuard.containsSecret(text) != expected) {
                    disagreements.add((expected ? "python=secret: " : "python=safe: ") + text.substring(0, Math.min(60, text.length())));
                }
            }
        }
        assertTrue(n > 50);
        assertTrue("Java guard disagrees with Python on:\n" + String.join("\n", disagreements), disagreements.isEmpty());
    }
}
