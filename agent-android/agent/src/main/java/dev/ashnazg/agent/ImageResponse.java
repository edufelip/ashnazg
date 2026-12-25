package dev.ashnazg.agent;

import java.nio.charset.StandardCharsets;
import java.util.Base64;
import org.json.JSONObject;

/**
 * Serializes a response that carries an image. JSONObject would copy the base64 about six times while it
 * looks for characters to escape, and base64 has none that need it. The image is found by its type, never
 * by searching the text, so labels and request ids cannot be mistaken for it.
 */
final class ImageResponse {
    /** The value of {@code result.data}. Any other serializer writes it as the same base64 string. */
    static final class Image {
        final byte[] bytes;
        Image(byte[] bytes) { this.bytes = bytes; }
        @Override public String toString() { return Base64.getEncoder().encodeToString(bytes); }
    }

    private ImageResponse() { }

    /** An image of this size fits in {@code maxBytes} next to {@code marks} overlay marks of at most 96 characters. */
    static int safeImageBytes(int maxBytes, int marks) {
        return (int) Math.max(0, (maxBytes - 64 * 1024 - marks * 96L) / 4 * 3);
    }

    /** One line of JSON, or null when it would be longer than {@code maxBytes}. Takes the result out of {@code response}. */
    static byte[] line(JSONObject response, int maxBytes) {
        JSONObject result = response.optJSONObject("result");
        Object data = result == null ? null : result.opt("data");
        if (!(data instanceof Image)) {
            byte[] line = (response.toString() + "\n").getBytes(StandardCharsets.UTF_8);
            return line.length > maxBytes ? null : line;
        }
        byte[] image = ((Image) data).bytes;
        result.remove("data");
        response.remove("result");
        String envelope = response.toString(), rest = result.toString();
        byte[] head = (envelope.substring(0, envelope.length() - 1) + (envelope.length() > 2 ? "," : "")
                + "\"result\":{\"data\":\"").getBytes(StandardCharsets.UTF_8);
        byte[] tail = ("\"" + (rest.length() > 2 ? "," : "") + rest.substring(1) + "}\n").getBytes(StandardCharsets.UTF_8);
        long encoded = (image.length + 2L) / 3 * 4, total = head.length + encoded + tail.length;
        if (total > maxBytes) return null; // before the large allocations
        byte[] line = new byte[(int) total];
        System.arraycopy(head, 0, line, 0, head.length);
        System.arraycopy(Base64.getEncoder().encode(image), 0, line, head.length, (int) encoded);
        System.arraycopy(tail, 0, line, line.length - tail.length, tail.length);
        return line;
    }
}
