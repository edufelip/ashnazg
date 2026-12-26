package dev.ashnazg.agent;

import static org.junit.Assert.*;
import java.nio.charset.StandardCharsets;
import java.util.Base64;
import java.util.Iterator;
import java.util.Random;
import org.json.JSONArray;
import org.json.JSONObject;
import org.junit.Test;

public final class ImageResponseTest {
    private static final int LIMIT = RpcServer.MAX_MESSAGE;
    private static final String[] HOSTILE = {"x", "", "\"data\":\"", "x\",\"result\":{\"data\":\"", "\\\"data\\\":\\\"", "}}\n{\"id\":1}", "\n", "\\", "\u0000\u2028\ud83d\ude00é/"};

    private static byte[] noise(int size) {
        byte[] bytes = new byte[size];
        new Random(size).nextBytes(bytes);
        return bytes;
    }

    /** Appended in uneven parts, as the encoder does. */
    private static ImageResponse.Image image(byte[] bytes) {
        ImageResponse.Image image = new ImageResponse.Image();
        for (int at = 0, part = 1; at < bytes.length; at += part, part = part * 7 % 50_021) {
            part = Math.min(part, bytes.length - at);
            image.append(java.util.Arrays.copyOfRange(bytes, at, at + part), part);
        }
        assertEquals(bytes.length, image.size());
        return image;
    }

    private static JSONObject response(Object id, Object data, String label) throws Exception {
        JSONObject mark = new JSONObject().put("id", 3).put("rect", new JSONArray().put(1).put(2).put(3).put(4)).put("text", label).put("data", label);
        return new JSONObject().put("jsonrpc", "2.0").put("id", id).put("result", new JSONObject()
                .put("mimeType", "image/png").put("label", label).put(label.isEmpty() ? "empty" : label, label).put("data", data)
                .put("marks", new JSONArray().put(mark)).put("width", 5));
    }

    private static void assertSameJson(Object expected, Object actual) throws Exception {
        if (expected instanceof JSONObject) {
            JSONObject a = (JSONObject) expected, b = (JSONObject) actual;
            assertEquals(a.length(), b.length());
            for (Iterator<String> keys = a.keys(); keys.hasNext(); ) { String key = keys.next(); assertSameJson(a.get(key), b.get(key)); }
        } else if (expected instanceof JSONArray) {
            JSONArray a = (JSONArray) expected, b = (JSONArray) actual;
            assertEquals(a.length(), b.length());
            for (int i = 0; i < a.length(); i++) assertSameJson(a.get(i), b.get(i));
        } else assertEquals(expected, actual);
    }

    /** The whole line must mean the same as the ordinary serialization, whatever the labels and the id hold. */
    @Test public void hostileLabelsAndIdsCannotMoveTheImage() throws Exception {
        for (String label : HOSTILE) for (Object id : new Object[] {7, label, JSONObject.NULL}) for (int size = 0; size < 5; size++) {
            byte[] image = noise(size);
            String line = new String(ImageResponse.line(response(id, image(image), label), LIMIT), StandardCharsets.UTF_8);
            assertEquals(line.length() - 1, line.indexOf('\n'));
            JSONObject read = new JSONObject(line);
            assertSameJson(response(id, Base64.getEncoder().encodeToString(image), label), read);
            assertArrayEquals(image, Base64.getDecoder().decode(read.getJSONObject("result").getString("data")));
        }
    }

    @Test public void anImageAloneStillMakesAWholeObject() throws Exception {
        JSONObject response = new JSONObject().put("result", new JSONObject().put("data", image(new byte[] {1, 2, 3})));
        assertEquals("{\"result\":{\"data\":\"AQID\"}}\n", new String(ImageResponse.line(response, LIMIT), StandardCharsets.UTF_8));
    }

    @Test public void onlyAnImageFromTheFastEncoderUsesThisWriter() throws Exception {
        assertTrue(ImageResponse.isIn(response(1, image(noise(9)), "x")));
        assertFalse(ImageResponse.isIn(response(1, "UklGRg==", "x")));
        assertFalse(ImageResponse.isIn(new JSONObject().put("id", 1).put("error", new JSONObject().put("message", "x"))));
        assertFalse(ImageResponse.isIn(new JSONObject().put("data", image(noise(9)))));
    }

    @Test public void base64IsRightWhereverThePiecesEnd() throws Exception {
        int piece = 48 * 1024;
        for (int size : new int[] {0, 1, 2, 3, piece - 1, piece, piece + 1, 3 * piece, 3 * piece + 2, 1_000_003}) {
            byte[] bytes = noise(size);
            String expected = Base64.getEncoder().encodeToString(bytes);
            assertEquals(expected, image(bytes).toString());
            byte[] line = ImageResponse.line(response(1, image(bytes), "x"), LIMIT);
            assertEquals(expected, new JSONObject(new String(line, StandardCharsets.UTF_8)).getJSONObject("result").getString("data"));
        }
    }

    @Test public void theLimitCountsEveryByteOfTheLine() throws Exception {
        int size = ImageResponse.line(response("é", image(noise(1000)), "é"), LIMIT).length;
        assertNotNull(ImageResponse.line(response("é", image(noise(1000)), "é"), size));
        assertNull(ImageResponse.line(response("é", image(noise(1000)), "é"), size - 1));
        assertNull(ImageResponse.line(response(1, image(new byte[LIMIT / 4 * 3]), "x"), LIMIT));
    }

    @Test public void aSafeImageFitsNextToItsMarks() throws Exception {
        int most = Integer.MIN_VALUE;
        for (int marks : new int[] {0, 1, 500, 5000}) {
            JSONArray all = new JSONArray();
            for (int i = 0; i < marks; i++) all.put(new JSONObject().put("id", Integer.MAX_VALUE).put("rect", new JSONArray().put(most).put(most).put(most).put(most)));
            ImageResponse.Image image = image(new byte[ImageResponse.safeImageBytes(LIMIT, marks)]);
            assertNotNull(ImageResponse.line(new JSONObject().put("id", 1).put("result", new JSONObject().put("marks", all).put("data", image)), LIMIT));
        }
        assertEquals(0, ImageResponse.safeImageBytes(LIMIT, 1_000_000));
    }
}
