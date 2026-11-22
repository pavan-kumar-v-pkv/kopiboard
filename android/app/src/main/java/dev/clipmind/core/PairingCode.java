package dev.clipmind.core;

import java.nio.charset.StandardCharsets;
import java.util.Base64;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Decodes "clipmind1:<base64url(json)>" pairing codes produced by `clipmind init` / `pair-code`.
 * The JSON is tiny and fixed ({"v":1,"r":"<relay>","k":"<base64url key>"}), so it is parsed with
 * regexes here to keep this class dependency-free and JVM-testable.
 */
public final class PairingCode {
    public static final String PREFIX = "clipmind1:";
    private static final Pattern FIELD = Pattern.compile("\"(v|r|k)\"\\s*:\\s*(\"((?:[^\"\\\\]|\\\\.)*)\"|\\d+)");

    public final String relayUrl; // "" when the group is nearby-only
    public final byte[] key;

    public PairingCode(String relayUrl, byte[] key) {
        this.relayUrl = relayUrl == null ? "" : relayUrl;
        this.key = key;
    }

    public static PairingCode decode(String code) {
        code = code.trim();
        if (!code.startsWith(PREFIX)) throw new IllegalArgumentException("Not a clipmind pairing code");
        String json;
        try {
            json = new String(Base64.getUrlDecoder().decode(code.substring(PREFIX.length())), StandardCharsets.UTF_8);
        } catch (IllegalArgumentException e) {
            throw new IllegalArgumentException("Pairing code is damaged (bad base64)");
        }
        String v = null, r = "", k = null;
        Matcher m = FIELD.matcher(json);
        while (m.find()) {
            String val = m.group(3) != null ? m.group(3).replace("\\/", "/").replace("\\\"", "\"") : m.group(2);
            switch (m.group(1)) {
                case "v": v = val; break;
                case "r": r = val; break;
                case "k": k = val; break;
            }
        }
        if (!"1".equals(v)) throw new IllegalArgumentException("Unsupported pairing code version: " + v);
        if (k == null) throw new IllegalArgumentException("Pairing code has no key");
        byte[] key = Base64.getUrlDecoder().decode(k);
        if (key.length != Crypto.KEY_SIZE) throw new IllegalArgumentException("Pairing code key has wrong length");
        return new PairingCode(r, key);
    }
}
