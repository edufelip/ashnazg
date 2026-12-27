package dev.ashnazg.agent;

import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Base64;
import java.util.List;
import org.json.JSONObject;

/**
 * Serializes a response that carries a {@link FastPng} image. JSONObject would copy the base64 about six
 * times, and quick calls would pile those copies up. The image is found by its type, never by searching
 * the text, so labels and request ids cannot be mistaken for it. Every other response goes through JSONObject.
 */
final class ImageResponse {
    /** The value of {@code result.data}. It grows in fixed pieces, so nothing is copied to make room. */
    static final class Image {
        private static final int PIECE = 48 * 1024; // whole groups of 3 bytes, so base64 can be made piece by piece
        private final List<byte[]> pieces = new ArrayList<>();
        private int size;

        int size() { return size; }

        void append(byte[] from, int length) {
            for (int done = 0; done < length; ) {
                int at = size % PIECE, count = Math.min(PIECE - at, length - done);
                if (at == 0) pieces.add(new byte[PIECE]);
                System.arraycopy(from, done, pieces.get(pieces.size() - 1), at, count);
                done += count;
                size += count;
            }
        }

        long base64Length() { return (size + 2L) / 3 * 4; }

        void base64(byte[] to, int at) {
            byte[] encoded = new byte[PIECE / 3 * 4];
            for (int i = 0; i < pieces.size(); i++) {
                byte[] piece = i < pieces.size() - 1 || size % PIECE == 0 ? pieces.get(i) : Arrays.copyOf(pieces.get(i), size % PIECE);
                int count = Base64.getEncoder().encode(piece, encoded);
                System.arraycopy(encoded, 0, to, at, count);
                at += count;
            }
        }

        /** The base64, so that any other serializer still writes the right value. */
        @Override public String toString() {
            byte[] all = new byte[(int) base64Length()];
            base64(all, 0);
            return new String(all, StandardCharsets.ISO_8859_1);
        }
    }

    private ImageResponse() { }

    static boolean isIn(JSONObject response) {
        JSONObject result = response.optJSONObject("result");
        return result != null && result.opt("data") instanceof Image;
    }

    /** An image of this size fits in {@code maxBytes} next to {@code marks} overlay marks of at most 96 characters. */
    static int safeImageBytes(int maxBytes, int marks) {
        return (int) Math.max(0, (maxBytes - 64 * 1024 - marks * 96L) / 4 * 3);
    }

    /** One line of JSON, or null when it would be longer than {@code maxBytes}. Takes the result out of {@code response}. */
    static byte[] line(JSONObject response, int maxBytes) {
        JSONObject result = (JSONObject) response.remove("result");
        Image image = (Image) result.remove("data");
        String envelope = response.toString(), rest = result.toString();
        byte[] head = (envelope.substring(0, envelope.length() - 1) + (envelope.length() > 2 ? "," : "")
                + "\"result\":{\"data\":\"").getBytes(StandardCharsets.UTF_8);
        byte[] tail = ("\"" + (rest.length() > 2 ? "," : "") + rest.substring(1) + "}\n").getBytes(StandardCharsets.UTF_8);
        long total = head.length + image.base64Length() + tail.length;
        if (total > maxBytes) return null; // before the large allocation
        byte[] line = Arrays.copyOf(head, (int) total);
        image.base64(line, head.length);
        System.arraycopy(tail, 0, line, line.length - tail.length, tail.length);
        return line;
    }
}
