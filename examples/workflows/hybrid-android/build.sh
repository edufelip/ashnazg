#!/bin/sh
# Runs entirely offline. Write to a fresh private directory, including the test signing key.
set -eu
umask 077
cd "$(dirname "$0")"
tools="$ANDROID_HOME/build-tools/35.0.0"
android="$ANDROID_HOME/platforms/android-35/android.jar"
out=$(mktemp -d "${TMPDIR:-/tmp}/hybrid.XXXXXXXX")
mkdir "$out/classes"
javac -encoding UTF-8 -classpath "$android" -d "$out/classes" HybridActivity.java
"$tools/d8" --min-api 34 --lib "$android" --output "$out" "$out"/classes/dev/ashnazg/hybrid/*.class
"$tools/aapt2" link -I "$android" --manifest AndroidManifest.xml -o "$out/unsigned.apk"
(cd "$out" && zip -q unsigned.apk classes.dex)
"$tools/zipalign" 4 "$out/unsigned.apk" "$out/aligned.apk"
keytool -genkeypair -keystore "$out/demo.p12" -storepass android -keypass android \
    -alias test -keyalg RSA -dname CN=Disposable -validity 3
"$tools/apksigner" sign --ks "$out/demo.p12" --ks-pass pass:android \
    --out "$out/hybrid.apk" "$out/aligned.apk"
"$tools/apksigner" verify "$out/hybrid.apk"
echo "$out/hybrid.apk"
