package dev.kopiboard.core;

import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Base64;
import java.util.Collections;
import java.util.List;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Decodes "kopiboard1:<base64url(json)>" pairing codes produced by `kopiboard init` / `pair-code`.
 * The JSON is tiny and fixed ({"v":1,"r":"<relay>","k":"<base64url key>","h":["ip:port",...]}),
 * so it is parsed with regexes here to keep this class dependency-free and JVM-testable.
 * "h" (optional) lists the computer's local addresses so the phone can dial it right after
 * scanning, even where mDNS discovery doesn't work.
 */
public final class PairingCode {
    public static final String PREFIX = "kopiboard1:";
    private static final String LEGACY_PREFIX = "clipmind1:"; // codes made before the rename
    private static final Pattern HOSTS = Pattern.compile("\"h\"\\s*:\\s*\\[([^\\]]*)\\]");
    private static final Pattern HOST = Pattern.compile("\"([0-9A-Za-z.:\\-]{1,64})\"");
    private static final Pattern FIELD = Pattern.compile("\"(v|r|k)\"\\s*:\\s*(\"((?:[^\"\\\\]|\\\\.)*)\"|\\d+)");

    public final String relayUrl; // "" when the group is nearby-only
    public final byte[] key;
    public final List<String> hosts; // "ip:port", may be empty

    public PairingCode(String relayUrl, byte[] key) {
        this(relayUrl, key, Collections.<String>emptyList());
    }

    public PairingCode(String relayUrl, byte[] key, List<String> hosts) {
        this.relayUrl = relayUrl == null ? "" : relayUrl;
        this.key = key;
        this.hosts = Collections.unmodifiableList(new ArrayList<>(hosts));
    }

    public static PairingCode decode(String code) {
        code = code.trim();
        String prefix = code.startsWith(PREFIX) ? PREFIX : code.startsWith(LEGACY_PREFIX) ? LEGACY_PREFIX : null;
        if (prefix == null) throw new IllegalArgumentException("Not a kopiboard pairing code");
        String json;
        try {
            json = new String(Base64.getUrlDecoder().decode(code.substring(prefix.length())), StandardCharsets.UTF_8);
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
        List<String> hosts = new ArrayList<>();
        Matcher hm = HOSTS.matcher(json);
        if (hm.find()) {
            Matcher h = HOST.matcher(hm.group(1));
            while (h.find() && hosts.size() < 8) hosts.add(h.group(1));
        }
        return new PairingCode(r, key, hosts);
    }
}
