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
# The PR's own device tests, with the agent exactly as committed and then only with `debuggable false`.
for kind in ("d", "n"):
    gradle = fix / "agent-android/agent/build.gradle"
    if kind == "n": change(gradle, "    testOptions {", "    buildTypes { debug { debuggable false } }\n    testOptions {")
    subprocess.run([sys.executable, str(root / "scripts/ci_gradle.py"), "--workdir", str(fix / "agent-android"), "--", ":agent:assembleDebug", ":agent:assembleDebugAndroidTest"], check=True)
    outputs = "agent-android/agent/build/outputs/apk"
    for apk in ("debug/agent-debug.apk", "androidTest/debug/agent-debug-androidTest.apk"):
        (out / f"device-{kind}" / outputs / apk).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(fix / outputs / apk, out / f"device-{kind}" / outputs / apk)
subprocess.run(["git", "checkout", "--", "."], cwd=fix, check=True)
