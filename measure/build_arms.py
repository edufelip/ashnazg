"""Build each arm twice, debuggable as today and `debuggable false`, under its own application id.
Only the application id, the manifest's reference to it and the debuggable flag differ from the commit.
usage: build_arms.py BASE_DIR FIX_DIR OUT"""
import pathlib, re, shutil, subprocess, sys
base, fix, out = (pathlib.Path(p).resolve() for p in sys.argv[1:4])
here = pathlib.Path(__file__).resolve().parent
JAVA = "agent-android/agent/src/main/java/dev/ashnazg/agent/"
root = here.parent
out.mkdir(exist_ok=True)

def change(path, old, new):
    text = path.read_text(); assert text.count(old) == 1, (path, old, text.count(old)); path.write_text(text.replace(old, new))

def json_arm(tree):
    """Write the base64 next to the JSON. Nothing is searched for, so no label can be mistaken for the key."""
    change(tree / JAVA / "RpcServer.java", '                    byte[] bytes = (response.toString() + "\\n").getBytes(StandardCharsets.UTF_8);',
           '                    byte[] bytes = wire(response);')
    change(tree / JAVA / "RpcServer.java", "    JSONObject dispatch(String raw) {", '''    static byte[] wire(JSONObject response) {
        JSONObject result = response.optJSONObject("result");
        if (result == null || !result.has("mimeType")) return (response.toString() + "\\n").getBytes(StandardCharsets.UTF_8);
        try {
            String image = (String) result.remove("data");
            String head = new JSONObject().put("jsonrpc", "2.0").put("id", response.get("id")).toString(), rest = result.toString();
            return new StringBuilder(head.length() + image.length() + rest.length() + 32).append(head, 0, head.length() - 1)
                    .append(",\\"result\\":{\\"data\\":\\"").append(image).append("\\",").append(rest, 1, rest.length()).append("}\\n").toString().getBytes(StandardCharsets.UTF_8);
        } catch (JSONException e) { throw new IllegalStateException(e); }
    }

    JSONObject dispatch(String raw) {''')

def lab(tree):
    for name in ("Lab", "ProtoPng"): shutil.copy(here / f"{name}.java", tree / JAVA / f"{name}.java")
    ui, rpc = tree / JAVA / "UiController.java", tree / JAVA / "RpcServer.java"
    change(ui, "    private static byte[] encodePng(", "    static byte[] encodePng(")
    change(ui, "    JSONObject logs(JSONObject params)", '''    synchronized JSONObject lab(JSONObject params) throws Exception {
        return params.has("rounds") ? Lab.variants(automation, params.getInt("rounds")) : Lab.selftest(automation);
    }

    JSONObject logs(JSONObject params)''')
    change(rpc, '            case "ui_wait":', '            case "lab": return ui.lab(params);\n            case "ui_wait":')

def build(tree, name, debuggable):
    gradle, manifest = tree / "agent-android/agent/build.gradle", tree / "agent-android/agent/src/main/AndroidManifest.xml"
    old = gradle.read_text(), manifest.read_text()
    change(gradle, "applicationId 'dev.ashnazg.agent'", f"applicationId 'dev.ashnazg.{name}'")
    if not debuggable: change(gradle, "    testOptions {", "    buildTypes { debug { debuggable false } }\n    testOptions {")
    change(manifest, 'android:name=".AgentInstrumentation" android:targetPackage="dev.ashnazg.agent"',
           f'android:name="dev.ashnazg.agent.AgentInstrumentation" android:targetPackage="dev.ashnazg.{name}"')
    subprocess.run([sys.executable, str(root / "scripts/ci_gradle.py"), "--workdir", str(tree / "agent-android"), "--", ":agent:assembleDebug"], check=True)
    shutil.copy(tree / "agent-android/agent/build/outputs/apk/debug/agent-debug.apk", out / f"{name}.apk")
    gradle.write_text(old[0]); manifest.write_text(old[1])

for debuggable, kind in ((True, "d"), (False, "n")): build(base, "base" + kind, debuggable)
for debuggable, kind in ((True, "d"), (False, "n")): build(fix, "fix" + kind, debuggable)
if "json" in sys.argv[4:]:
    json_arm(fix)
    for debuggable, kind in ((True, "d"), (False, "n")): build(fix, "json" + kind, debuggable)
subprocess.run(["git", "checkout", "--", "."], cwd=fix, check=True)
lab(fix)
build(fix, "labd", True); build(fix, "labn", False)
