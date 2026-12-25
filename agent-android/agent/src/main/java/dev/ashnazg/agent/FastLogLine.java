package dev.ashnazg.agent;

/** Prototype tag parser. isSpace covers the Unicode White_Space set, which is what \\s matches on Android. */
final class FastLogLine {
    private FastLogLine() {}

    static boolean matchesTag(String line, String expectedTag) {
        return expectedTag != null && expectedTag.equals(tag(line));
    }

    /** Fields four and five of the epoch format, without a regular expression per buffered line. */
    static String tag(String line) {
        int end = line.length(), start = 0;
        while (end > 0 && line.charAt(end - 1) <= ' ') end--;
        while (start < end && line.charAt(start) <= ' ') start++;
        String priority = null;
        for (int field = 0, at = start; at < end; field++) {
            int stop = at;
            while (stop < end && !isSpace(line.charAt(stop))) stop++;
            if (field == 3) priority = line.substring(at, stop);
            else if (field == 4) return tag(priority, line.substring(at, stop));
            at = stop;
            while (at < end && isSpace(line.charAt(at))) at++;
        }
        return null;
    }

    private static boolean isSpace(char c) {
        return c == ' ' || (c >= '\t' && c <= '\r') || (c >= 0x85 && (c == 0x85 || c == 0xA0 || c == 0x1680
                || (c >= 0x2000 && c <= 0x200A) || c == 0x2028 || c == 0x2029 || c == 0x202F || c == 0x205F || c == 0x3000));
    }

    private static String tag(String priority, String rawTag) {
        if (priority.length() != 1 || !"VDIWEF".contains(priority)) {
            int slash = priority.indexOf('/');
            if (slash >= 0) rawTag = priority.substring(slash + 1);
        }
        return rawTag.endsWith(":") ? rawTag.substring(0, rawTag.length() - 1) : rawTag;
    }
}
