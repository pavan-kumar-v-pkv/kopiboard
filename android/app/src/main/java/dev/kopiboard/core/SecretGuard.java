package dev.kopiboard.core;

import java.util.Arrays;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Port of kopiboard/secret_guard.py. Runs on the phone before anything is sent, so a password or
 * API key copied on the phone never leaves it. Desktop peers re-check on receive as well.
 * Kept in sync with the Python rules by SecretGuardTest (same samples as evals/data/secrets.jsonl).
 */
public final class SecretGuard {
    private SecretGuard() {}

    private static final List<Pattern> KNOWN = Arrays.asList(
        Pattern.compile("\\b(AKIA|ASIA|AGPA|AIDA|AROA|ANPA)[0-9A-Z]{16}\\b"),
        Pattern.compile("(?i)aws.{0,20}?(secret|private).{0,20}?['\"=:\\s]([A-Za-z0-9/+=]{40})\\b"),
        Pattern.compile("\\b(gh[pousr]_[A-Za-z0-9]{36,255}|github_pat_[A-Za-z0-9_]{22,255})\\b"),
        Pattern.compile("\\bglpat-[A-Za-z0-9\\-_]{20,}\\b"),
        Pattern.compile("\\bsk-ant-[A-Za-z0-9\\-_]{20,}\\b"),
        Pattern.compile("\\bsk-(proj-|svcacct-|admin-)?[A-Za-z0-9\\-_]{20,}\\b"),
        Pattern.compile("\\bAIza[0-9A-Za-z\\-_]{35}\\b"),
        Pattern.compile("\\bxox[abposr]-[0-9A-Za-z\\-]{10,}\\b"),
        Pattern.compile("https://hooks\\.slack\\.com/services/T[0-9A-Z]+/B[0-9A-Z]+/[0-9A-Za-z]+"),
        Pattern.compile("\\b(sk|rk)_(live|test)_[0-9A-Za-z]{20,}\\b"),
        Pattern.compile("\\bSK[0-9a-fA-F]{32}\\b"),
        Pattern.compile("\\bSG\\.[A-Za-z0-9\\-_]{22}\\.[A-Za-z0-9\\-_]{43}\\b"),
        Pattern.compile("\\bnpm_[A-Za-z0-9]{36}\\b"),
        Pattern.compile("\\bhf_[A-Za-z0-9]{34,}\\b"),
        Pattern.compile("-----BEGIN (RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY( BLOCK)?-----"),
        Pattern.compile("\\beyJ[A-Za-z0-9\\-_]{8,}\\.eyJ[A-Za-z0-9\\-_]{8,}\\.[A-Za-z0-9\\-_]{8,}\\b"),
        Pattern.compile("\\b(postgres(ql)?|mysql|mongodb(\\+srv)?|redis|amqp)://[^\\s:/@]+:[^\\s@/]{3,}@"),
        Pattern.compile("\\bhttps?://[^\\s:/@]+:[^\\s@/]{3,}@[^\\s]+")
    );

    private static final Pattern ASSIGNMENT = Pattern.compile(
        "(?i)(?<![a-z])(pass(word|wd)?|pwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret|private[_-]?key)"
        + "\\b\\s*[:=]\\s*['\"]?([^\\s'\"]{6,})");
    private static final Pattern PLACEHOLDER = Pattern.compile(
        "(?i)^(\\$\\{?\\w+\\}?|<[^>]+>|x{4,}|\\*{4,}|your[_-]|changeme$|example|dummy|placeholder|os\\.environ|process\\.env|getenv|null$|none$|true$|false$)");
    private static final Pattern CODE_VALUE = Pattern.compile("^[A-Za-z_]\\w*(\\.[A-Za-z_]\\w*)+(\\(|$)|^[A-Za-z_]\\w*\\(");
    private static final Pattern TOKEN = Pattern.compile("[A-Za-z0-9+/=_\\-]{24,}");
    private static final Pattern HEX = Pattern.compile("[0-9a-fA-F]+");
    private static final Pattern SRI = Pattern.compile("(?i)^sha(256|384|512)-.*");

    public static boolean containsSecret(String text) {
        if (text == null || text.isEmpty()) return false;
        for (Pattern p : KNOWN) if (p.matcher(text).find()) return true;
        Matcher a = ASSIGNMENT.matcher(text);
        while (a.find()) {
            String v = a.group(3);
            if (PLACEHOLDER.matcher(v).find() || CODE_VALUE.matcher(v).lookingAt()) continue;
            return true;
        }
        Matcher t = TOKEN.matcher(text);
        while (t.find()) if (looksRandom(t.group())) return true;
        return false;
    }

    static boolean looksRandom(String tok) {
        if (HEX.matcher(tok).matches() || SRI.matcher(tok).matches()) return false;
        int classes = (tok.matches(".*[a-z].*") ? 1 : 0) + (tok.matches(".*[A-Z].*") ? 1 : 0) + (tok.matches(".*[0-9].*") ? 1 : 0);
        if (classes < 3) return false;
        if (tok.chars().filter(c -> c == '/').count() >= 2) return false;
        double bar = Math.min(4.2, 0.85 * (Math.log(tok.length()) / Math.log(2)));
        return entropy(tok) >= bar;
    }

    static double entropy(String s) {
        Map<Character, Integer> counts = new HashMap<>();
        for (char c : s.toCharArray()) counts.merge(c, 1, Integer::sum);
        double h = 0;
        for (int c : counts.values()) {
            double p = (double) c / s.length();
            h -= p * (Math.log(p) / Math.log(2));
        }
        return h;
    }
}
