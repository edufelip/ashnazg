package dev.ashnazg.agent;

import static org.junit.Assert.*;
import java.nio.charset.StandardCharsets;
import java.util.Base64;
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

    private static JSONObject response(Object id, Object data, String label) {
        JSONObject mark = new JSONObject().put("id", 3).put("rect", new JSONArray().put(1).put(2).put(3).put(4)).put("text", label).put("data", label);
        return new JSONObject().put("jsonrpc", "2.0").put("id", id).put("result", new JSONObject()
                .put("mimeType", "image/png").put("label", label).put(label.isEmpty() ? "empty" : label, label).put("data", data)
                .put("marks", new JSONArray().put(mark)).put("width", 5));
    }

    /** The whole line must mean the same as the ordinary serialization, whatever the labels and the id hold. */
    @Test public void hostileLabelsAndIdsCannotMoveTheImage() {
        for (String label : HOSTILE) for (Object id : new Object[] {7, label, JSONObject.NULL}) for (int size = 0; size < 5; size++) {
            byte[] image = noise(size);
            String line = new String(ImageResponse.line(response(id, new ImageResponse.Image(image), label), LIMIT), StandardCharsets.UTF_8);
            assertEquals(line.length() - 1, line.indexOf('\n'));
            JSONObject read = new JSONObject(line);
            assertTrue(line, read.similar(response(id, Base64.getEncoder().encodeToString(image), label)));
            assertArrayEquals(image, Base64.getDecoder().decode(read.getJSONObject("result").getString("data")));
        }
    }

    @Test public void anImageAloneStillMakesAWholeObject() {
        JSONObject response = new JSONObject().put("result", new JSONObject().put("data", new ImageResponse.Image(new byte[] {1, 2, 3})));
        assertEquals("{\"result\":{\"data\":\"AQID\"}}\n", new String(ImageResponse.line(response, LIMIT), StandardCharsets.UTF_8));
    }

    @Test public void responsesWithoutAnImageAreWrittenAsBefore() {
        for (String label : HOSTILE) {
            JSONObject text = response(1, label, label), error = new JSONObject().put("id", 1).put("error", new JSONObject().put("message", label));
            assertArrayEquals((text + "\n").getBytes(StandardCharsets.UTF_8), ImageResponse.line(text, LIMIT));
            assertArrayEquals((error + "\n").getBytes(StandardCharsets.UTF_8), ImageResponse.line(error, LIMIT));
        }
    }

    @Test public void theLimitCountsEveryByteOfTheLine() {
        for (Object data : new Object[] {new ImageResponse.Image(noise(1000)), "plain"}) {
            int size = ImageResponse.line(response("é", data, "é"), LIMIT).length;
            assertNotNull(ImageResponse.line(response("é", data, "é"), size));
            assertNull(ImageResponse.line(response("é", data, "é"), size - 1));
        }
        assertNull(ImageResponse.line(response(1, new ImageResponse.Image(new byte[LIMIT / 4 * 3]), "x"), LIMIT));
    }

    @Test public void aSafeImageFitsNextToItsMarks() {
        int most = Integer.MIN_VALUE;
        for (int marks : new int[] {0, 1, 500, 5000}) {
            JSONArray all = new JSONArray();
            for (int i = 0; i < marks; i++) all.put(new JSONObject().put("id", Integer.MAX_VALUE).put("rect", new JSONArray().put(most).put(most).put(most).put(most)));
            byte[] image = new byte[ImageResponse.safeImageBytes(LIMIT, marks)];
            assertNotNull(ImageResponse.line(new JSONObject().put("id", 1).put("result", new JSONObject().put("marks", all).put("data", new ImageResponse.Image(image))), LIMIT));
        }
        assertEquals(0, ImageResponse.safeImageBytes(LIMIT, 1_000_000));
    }
}
