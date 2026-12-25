"""A02: a profile holds only what the checkout says literally. The rest goes to review."""

import copy
import itertools
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.experience import project_profile
from scripts.experience.project_profile import REASONS, evaluate, load_request, save_profile

ROOT = Path(__file__).resolve().parents[1]
ADOPTION = ROOT / "examples" / "adoption"
PLUGIN = "plugins { id 'com.android.application' }\n"
LAUNCHER = """<intent-filter>
  <action android:name="android.intent.action.MAIN"/>
  <category android:name="android.intent.category.LAUNCHER"/>
</intent-filter>"""


def manifest(body, attributes=""):
    return ('<manifest xmlns:android="http://schemas.android.com/apk/res/android" '
            f'xmlns:tools="http://schemas.android.com/tools"{attributes}><application>{body}</application></manifest>')


HOME = manifest(f'<activity android:name=".Home">{LAUNCHER}</activity>')


def request(files, *, variant=None, module=None, present=("gradlew",), skipped=()):
    return {"schema": 1, "files": dict(files), "present": list(present),
            "skipped": [{"path": path, "reason": reason} for path, reason in skipped],
            "variant": variant, "module": module}


def android(body, *, head=PLUGIN, tail="", kotlin=False, extra=None, **options):
    """Evaluate one module named :mobile whose android block holds *body*."""
    suffix = ".kts" if kotlin else ""
    files = {f"settings.gradle{suffix}": 'include(":mobile")\n',
             f"mobile/build.gradle{suffix}": f"{head}android {{\n{body}\n}}\n{tail}",
             "mobile/src/main/AndroidManifest.xml": HOME}
    files.update(extra or {})
    return evaluate(request({key: value for key, value in files.items() if value is not None}, **options))


def ids(report):
    return {item["variant"]: item["application_id"] for item in report["candidates"]}


def reasons(report):
    return {item["reason"] for item in report["review"]}


BASE = "namespace 'com.demo.code'\ndefaultConfig { applicationId 'com.demo' }\n"


class WorkedExampleTests(unittest.TestCase):
    def test_literal_flavor_suffix(self):
        example = {"given": {"applicationId": "com.demo", "flavor": "dev", "suffix": ".dev"},
                   "expect": {"package": "com.demo.dev"}}
        given = example["given"]
        report = android(f"""
            namespace 'com.demo'
            defaultConfig {{ applicationId '{given["applicationId"]}' }}
            flavorDimensions 'stage'
            productFlavors {{ {given["flavor"]} {{ applicationIdSuffix '{given["suffix"]}' }} }}
        """, variant="devDebug")
        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(report["profile"]["application_id"], example["expect"]["package"])
        self.assertEqual(report["profile"]["launch_component"], "com.demo.dev/com.demo.Home")
        self.assertEqual(report["profile"]["build_args"], ["./gradlew", ":mobile:assembleDevDebug"])
        self.assertEqual(report["profile"]["test_args"], ["./gradlew", ":mobile:testDevDebugUnitTest"])
        self.assertEqual(report["live_execution"], "not_performed")

    def test_computed_suffix_stays_unresolved(self):
        report = android(BASE + """
            flavorDimensions 'stage'
            productFlavors {
                dev { applicationIdSuffix System.getenv('STAGE') ?: '.dev' }
                shop { }
            }
        """, variant="devDebug")
        self.assertEqual(ids(report), {"devDebug": None, "devRelease": None,
                                       "shopDebug": "com.demo", "shopRelease": "com.demo"})
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(report["selection"]["status"], "unresolved")
        self.assertIsNone(report["profile"])
        entry = next(item for item in report["review"] if item["reason"] == "computed_value")
        self.assertEqual((entry["file"], entry["line"], entry["module"], entry["part"], entry["subject"]),
                         ("mobile/build.gradle", 8, ":mobile", "dev", "applicationIdSuffix"))
        self.assertIn("application_id", entry["withholds"])


class ExampleRootTests(unittest.TestCase):
    def test_both_roots_match_their_declared_launch_targets(self):
        expected = json.loads((ADOPTION / "project-profile.expected.json").read_text())
        self.assertEqual(sorted(expected), sorted(path.name for path in ADOPTION.glob("project-profile-*")))
        for name, declared in expected.items():
            with self.subTest(root=name):
                report = evaluate(load_request(ADOPTION / name))
                self.assertEqual({item["variant"]: [item["application_id"], item["activities"][0]["name"]]
                                  for item in report["candidates"]}, declared["targets"])
                self.assertEqual({(item["module"], item["cwd"], item["status"]) for item in report["candidates"]},
                                 {(declared["module"], declared["cwd"], "resolved")})
                self.assertEqual(report["application_ids"],
                                 sorted({target[0] for target in declared["targets"].values()}))
                self.assertEqual(report["selection"]["status"], "not_requested")
                self.assertEqual(report["outcome"], "inconclusive")

    def test_expo_root_lists_scripts_as_arguments_and_the_gradle_root_its_library(self):
        expo = evaluate(load_request(ADOPTION / "project-profile-expo"))
        self.assertEqual([(item["name"], item["args"]) for item in expo["scripts"]],
                         [("android", ["npm", "run", "android"]), ("test", ["npm", "run", "test"])])
        gradle = evaluate(load_request(ADOPTION / "project-profile-gradle"))
        self.assertEqual(gradle["other_modules"], [{"build": ".", "module": ":routing", "kind": "library",
                                                    "file": "routing/build.gradle.kts"}])
        self.assertEqual(gradle["candidates"][0]["activities"],
                         [{"name": "com.example.parcels.ui.Rounds",
                           "alias_of": "com.example.parcels.rounds.RoundsActivity"}])

    def test_two_fresh_copies_give_the_same_decision_without_side_effects(self):
        refuse = AssertionError("the profile must not run, connect or start anything")
        for name, variant, package in (("project-profile-expo", "previewDebug", "com.example.fieldnotes.preview"),
                                       ("project-profile-gradle", "southTrialRelease", "org.example.southparcels.trial")):
            reports = []
            for _ in range(2):
                with tempfile.TemporaryDirectory() as directory:
                    copy_root = Path(directory) / "checkout"
                    shutil.copytree(ADOPTION / name, copy_root)
                    before = {path: path.read_bytes() for path in sorted(copy_root.rglob("*")) if path.is_file()}
                    with patch("socket.socket", side_effect=refuse), patch("subprocess.Popen", side_effect=refuse), \
                            patch("os.system", side_effect=refuse), patch("os.posix_spawn", side_effect=refuse):
                        reports.append(evaluate(load_request(copy_root, variant=variant)))
                    after = {path: path.read_bytes() for path in sorted(copy_root.rglob("*")) if path.is_file()}
                    self.assertEqual(after, before)
            self.assertEqual(reports[0], reports[1])
            self.assertEqual((reports[0]["outcome"], reports[0]["profile"]["application_id"]), ("passed", package))
            self.assertNotIn(tempfile.gettempdir(), json.dumps(reports[0]))


class SelectionTests(unittest.TestCase):
    TWO = (BASE + "flavorDimensions 'region', 'stage'\nproductFlavors {\n"
           "eu { dimension 'region' }\nus { dimension 'region' }\nproduction { dimension 'stage' }\n}\n")

    def test_package_script_is_never_run_and_two_matching_flavors_stay_undecided(self):
        with tempfile.TemporaryDirectory() as directory:
            root, sentinel = Path(directory) / "checkout", Path(directory) / "sentinel"
            (root / "mobile/src/main").mkdir(parents=True)
            scripts = {name: f"touch {sentinel}" for name in ("preinstall", "build", "production")}
            (root / "package.json").write_text(json.dumps({"scripts": scripts}))
            (root / "package-lock.json").write_text("{}")
            (root / "gradlew").write_text(f"#!/bin/sh\ntouch {sentinel}\n")
            (root / "gradlew").chmod(0o755)
            (root / "settings.gradle").write_text(f"include ':mobile'\n'touch {sentinel}'.execute()\n")
            (root / "mobile/build.gradle").write_text(PLUGIN + f"android {{\n{self.TWO}}}\n")
            (root / "mobile/src/main/AndroidManifest.xml").write_text(HOME)
            report = evaluate(load_request(root, variant="production"))
            self.assertFalse(sentinel.exists())
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertIsNone(report["profile"])
        self.assertEqual(report["selection"]["status"], "ambiguous")
        self.assertEqual(report["selection"]["matches"], [
            {"build": ".", "module": ":mobile", "variant": variant}
            for variant in ("euProductionDebug", "euProductionRelease", "usProductionDebug", "usProductionRelease")])
        self.assertEqual(report["scripts"][0]["args"], ["npm", "run", "build"])

    def test_the_hint_is_exact_and_never_inferred(self):
        self.assertEqual(android(self.TWO, variant="usProductionRelease")["profile"]["variant"], "usProductionRelease")
        for hint, status in ((None, "not_requested"), ("prod", "not_found"), ("usproductionrelease", "not_found"),
                             ("us", "ambiguous"), ("release", "ambiguous")):
            with self.subTest(hint=hint):
                report = android(self.TWO, variant=hint)
                self.assertEqual((report["selection"]["status"], report["profile"], report["outcome"]),
                                 (status, None, "inconclusive"))

    def test_one_flavor_or_build_type_may_name_the_only_match(self):
        self.assertEqual(android(BASE, variant="release")["profile"]["variant"], "release")

    def test_two_apps_need_a_module(self):
        extra = {"settings.gradle": "include ':mobile', ':tv'\n",
                 "tv/build.gradle": PLUGIN + "android { namespace 'com.tv'; defaultConfig { applicationId 'com.tv' } }",
                 "tv/src/main/AndroidManifest.xml": HOME}
        self.assertEqual(android(BASE, extra=extra, variant="debug")["selection"]["status"], "ambiguous")
        self.assertEqual(android(BASE, extra=extra, variant="debug", module=":tv")["profile"]["application_id"], "com.tv")

    def test_an_unreadable_module_prevents_a_choice_unless_the_module_is_named(self):
        extra = {"settings.gradle": "include ':mobile', ':tv'\n",
                 "tv/build.gradle": PLUGIN + "apply from: 'flavors.gradle'\nandroid { }"}
        report = android(BASE, extra=extra, variant="debug")
        self.assertEqual((report["selection"]["status"], report["profile"]), ("incomplete", None))
        self.assertEqual(android(BASE, extra=extra, variant="debug", module=":mobile")["outcome"], "passed")
        self.assertEqual(android(BASE, extra=extra, variant="debug", module=":tv")["selection"]["status"], "incomplete")


class GradleRuleTests(unittest.TestCase):
    def test_suffixes_join_in_gradle_order_and_the_first_dimension_wins(self):
        report = android("""
            namespace 'com.demo.code'
            defaultConfig { applicationId 'com.demo'; applicationIdSuffix 'base' }
            flavorDimensions 'brand', 'stage'
            productFlavors {
                dev { dimension 'stage'; applicationIdSuffix '.dev'; applicationId 'com.stage' }
                blue { dimension 'brand'; applicationId 'com.blue' }
                plain { dimension 'brand' }
            }
            buildTypes { debug { applicationIdSuffix 'debug' } }
        """)
        self.assertEqual(ids(report), {
            "blueDevDebug": "com.blue.base.dev.debug", "blueDevRelease": "com.blue.base.dev",
            "plainDevDebug": "com.stage.base.dev.debug", "plainDevRelease": "com.stage.base.dev"})

    def test_kotlin_forms(self):
        report = android("""
            namespace = "com.demo.code"
            defaultConfig { applicationId = "com.demo" }
            flavorDimensions += "stage"
            productFlavors {
                register("dev") { applicationIdSuffix = ".dev" }
                maybeCreate("shop")
            }
            buildTypes {
                getByName("debug") { applicationIdSuffix = ".debug" }
                release { isMinifyEnabled = true }
                create("bench") {
                    initWith(getByName("debug"))
                    matchingFallbacks += listOf("release")
                }
            }
        """, head='plugins { id("com.android.application"); kotlin("android") }\n', kotlin=True)
        self.assertEqual(ids(report), {
            "devBench": "com.demo.dev.debug", "devDebug": "com.demo.dev.debug", "devRelease": "com.demo.dev",
            "shopBench": "com.demo.debug", "shopDebug": "com.demo.debug", "shopRelease": "com.demo"})
        self.assertEqual({item["status"] for item in report["candidates"]}, {"resolved"})

    def test_init_with_copies_the_suffix_at_that_moment(self):
        report = android(BASE + """
            buildTypes {
                early { initWith debug }
                debug { applicationIdSuffix '.debug' }
                late { applicationIdSuffix '.gone'; initWith(buildTypes.debug) }
                own { initWith debug; applicationIdSuffix '.own' }
            }
        """)
        self.assertEqual(ids(report), {"debug": "com.demo.debug", "early": "com.demo", "late": "com.demo.debug",
                                       "own": "com.demo.own", "release": "com.demo"})

    def test_namespace_is_the_fallback_id_and_names_relative_activities(self):
        report = android("namespace 'com.demo.code'\nbuildTypes { debug { applicationIdSuffix '.x' } }", variant="debug")
        self.assertEqual(report["profile"]["launch_component"], "com.demo.code.x/com.demo.code.Home")
        self.assertIn("application_id_missing", reasons(android("compileSdk 35")))

    def test_unit_tests_are_proposed_only_for_the_tested_build_type(self):
        def tested(report):
            return {item["variant"]: item["test_args"] is not None for item in report["candidates"]}
        self.assertEqual(tested(android(BASE)), {"debug": True, "release": False})
        self.assertEqual(tested(android(BASE + "testBuildType 'release'")), {"debug": False, "release": True})
        computed = android(BASE + "testBuildType project.type")
        self.assertEqual(tested(computed), {"debug": False, "release": False})
        self.assertEqual(ids(computed)["debug"], "com.demo")
        self.assertIn("computed_value", reasons(computed))

    def test_comments_and_strings_are_not_declarations(self):
        report = android("""
            // applicationId 'com.line'
            /* productFlavors { fake { } } */
            namespace "com.demo.code" // namespace 'com.trailing'
            defaultConfig {
                applicationId 'com.demo' /* applicationIdSuffix '.block' */
                buildConfigField 'String', 'NOTE', '"applicationIdSuffix \\'.text\\' // not a comment"'
                resValue "string", "url", "https://example.org/*"
                versionName "${rootProject.ext.version ?: "applicationId 'com.nested' }"}"
                def pattern = ~/applicationId "com.slashy" }/
                def long = '''
                    applicationId 'com.triple'
                '''
            }
        """, variant="debug")
        self.assertEqual(report["review"], [])
        self.assertEqual(report["profile"]["application_id"], "com.demo")

    def test_settings_blocks_that_do_not_touch_the_id_are_ignored(self):
        report = android(BASE + """
            if (audit) { defaultConfig { testInstrumentationRunner 'example.Runner' } }
            buildTypes.each { type -> type.buildConfigField 'String', 'ID', "x" }
            buildTypes { all { minifyEnabled false } }
        """, tail="println android.defaultConfig.applicationId\ndef root = new XmlSlurper()\nroot = null\n", variant="debug")
        self.assertEqual((report["outcome"], report["review"]), ("passed", []))


class ReviewTests(unittest.TestCase):
    FLAVORS = "flavorDimensions 'stage'\nproductFlavors { dev { applicationIdSuffix '.dev' } }\n"

    def assertWithheld(self, report, reason, fields=("application_id",)):
        self.assertIn(reason, reasons(report))
        self.assertTrue(report["candidates"] or "variants" in fields)
        for item in report["candidates"]:
            self.assertEqual(item["status"], "review")
            for field in fields:
                self.assertFalse(item.get("variant" if field == "variants" else field), (field, item))
        self.assertNotEqual(report["outcome"], "passed")

    def test_ids_that_are_not_literal(self):
        cases = {
            "computed_value": ["applicationId appId", "applicationId 'com.' + name", "applicationId \"com.$name\"",
                               "applicationId 'com.demo' + '.x'", "applicationId = 'com.demo'.concat('x')",
                               "applicationId 'com.\\u0061'", "applicationId = flag ? 'com.a' : 'com.b'",
                               "applicationId 'com.demo'\n    .concat('x')", "applicationId = readId('com.demo')"],
            "version_catalog": ["applicationId = libs.versions.appId.get()"],
            "invalid_application_id": ["applicationId 'demo'", "applicationId 'com.demo; rm -rf'",
                                       "applicationId 'com.1demo'"],
            "declared_elsewhere": ["applicationId 'com.demo'\nif (x) { applicationId 'com.other' }",
                                   "applicationId 'com.demo'\nsetApplicationId('com.other')",
                                   "applicationId 'com.demo'\nsetProperty('applicationId', 'com.other')",
                                   "with { applicationId = 'com.demo' }"],
        }
        for reason, lines in cases.items():
            for line in lines:
                with self.subTest(line=line):
                    self.assertWithheld(android("namespace 'com.demo'\ndefaultConfig {\n" + line + "\n}", variant="debug"),
                                        reason, ("application_id", "launch_component"))

    def test_ids_changed_outside_the_known_blocks(self):
        for tail in ("android.applicationVariants.all { v -> v.mergedFlavor.applicationId = 'com.other' }",
                     "androidComponents { onVariants(selector().all()) { it.applicationId.set('com.other') } }",
                     "android.defaultConfig.applicationId = 'com.other'",
                     "afterEvaluate { android { defaultConfig { applicationIdSuffix '.late' } } }",
                     "ext.common = { applicationIdSuffix '.late' }",
                     "android.defaultConfig(rootProject.ext.common)", "android { defaultConfig rootProject.ext.common }"):
            with self.subTest(tail=tail):
                self.assertWithheld(android(BASE, tail=tail, variant="debug"), "declared_elsewhere")

    def test_variants_that_cannot_be_listed(self):
        cases = {
            "included_script": [("", "apply from: '../common.gradle'"), ("", "apply { from('../common.gradle') }"),
                                ("", "project.apply { from '../common.gradle' }"), ("", "project.apply from: '../common.gradle'"),
                                ("", "if (x) {\n apply from: rootProject.file('common.gradle')\n}")],
            "variant_filter": [("variantFilter { setIgnore(true) }", ""),
                               ("", "androidComponents { beforeVariants { it.enable = false } }")],
            "declared_elsewhere": [("", "android.productFlavors.create('x')"), ("", "android.buildTypes.create('x')"),
                                   ("if (x) { flavorDimensions 'more' }", "")],
            "unsupported_statement": [("buildTypes { if (x) { extra { } } }", ""),
                                      ("buildTypes { names.each { create(it) } }", ""),
                                      ("buildTypes { create(name) { } }", ""),
                                      ("productFlavors { create('dev') { } }", ""),
                                      ("buildTypes { getByName('nope') { } }", "")],
            "flavor_dimension": [("productFlavors { dev { dimension 'other' } }", ""),
                                 ("flavorDimensions 'stage', 'unused'", ""),
                                 ("flavorDimensions 'stage', 'stage'\nproductFlavors { dev { dimension 'stage' } }", "")],
            "build_script_syntax": [("defaultConfig {", ""), ("versionName 'open", ""), ("/* open", "")],
        }
        for reason, scripts in cases.items():
            for body, tail in scripts:
                with self.subTest(body=body, tail=tail):
                    report = android(BASE + self.FLAVORS + body, tail=tail, variant="devDebug")
                    self.assertWithheld(report, reason, ("variants", "application_id", "build_args", "launch_component"))
                    self.assertEqual(report["selection"]["status"], "incomplete")

    def test_dimensions_are_required_when_several_exist(self):
        for body in ("productFlavors { dev { } }",
                     "flavorDimensions 'a', 'b'\nproductFlavors { dev { dimension 'a' }\n shop { } }",
                     "flavorDimensions name\nproductFlavors { dev { } }",
                     "flavorDimensions 'a'\nproductFlavors { dev { dimension name } }"):
            with self.subTest(body=body):
                report = android(BASE + body, variant="devDebug")
                self.assertEqual([item["variant"] for item in report["candidates"]], [None])
                self.assertEqual(report["selection"]["status"], "incomplete")

    def test_kotlin_statements_that_only_groovy_would_accept(self):
        for body in ("buildTypes { bench { } }", 'buildTypes { "release" { } }', "buildTypes { val bench by creating { } }",
                     'buildTypes { create("bench")\nbench { } }', 'productFlavors { debug { } }'):
            with self.subTest(body=body):
                report = android('namespace = "com.demo"\n' + body, kotlin=True,
                                 head='plugins { id("com.android.application") }\n', variant="debug")
                self.assertWithheld(report, "unsupported_statement", ("variants",))

    def test_init_with_that_cannot_be_followed(self):
        for body in ("buildTypes { bench { initWith other } }", "buildTypes { bench { initWith(pick()) } }",
                     "buildTypes { register('bench') { initWith debug } }",
                     "flavorDimensions 's'\nproductFlavors { a { }\n b { initWith a } }"):
            with self.subTest(body=body):
                self.assertIn("init_with", reasons(android(BASE + body)))
                self.assertNotIn("com.demo", {item["application_id"] for item in android(BASE + body)["candidates"]
                                              if "bench" in item["variant"] or "b" in item["flavors"]})

    def test_init_with_of_a_source_whose_suffix_is_not_known(self):
        computed = "debug { applicationIdSuffix \".${System.getenv('USER')}\" }\n"
        for body in (computed + "bench { initWith debug }", computed + "bench { initWith debug }\nlast { initWith bench }",
                     "bench { initWith pick() }\nlast { initWith bench }"):
            with self.subTest(body=body):
                report = android(BASE + "buildTypes { " + body + " }", variant="last" if "last" in body else "bench")
                self.assertNotEqual(report["outcome"], "passed")
                for item in report["candidates"]:
                    if item["build_type"] in {"bench", "last"}:
                        self.assertEqual((item["application_id"], item["launch_component"], item["status"], item["review"]),
                                         (None, None, "review", ["init_with"]))
        # So does a later copy of a build type whose suffix is known.
        report = android(BASE + "buildTypes { " + computed + "own { initWith debug; initWith release } }", variant="own")
        self.assertEqual((report["outcome"], report["profile"]["application_id"]), ("passed", "com.demo"))
        # A literal suffix that comes later replaces the copied one.
        report = android(BASE + "buildTypes { " + computed + "own { initWith debug; applicationIdSuffix '.own' } }", variant="own")
        self.assertEqual((report["outcome"], report["profile"]["application_id"]), ("passed", "com.demo.own"))

    def test_init_with_outside_the_build_types_block(self):
        tail = "android.buildTypes.getByName('debug').initWith(android.buildTypes.release)"
        self.assertWithheld(android(BASE, tail=tail, variant="debug"), "init_with")

    def test_plugins(self):
        body = BASE
        alias = "plugins { alias(libs.plugins.android.application) }\n"
        listed = android(body, head=alias, variant="debug")
        self.assertEqual((listed["outcome"], reasons(listed)), ("passed", {"version_catalog"}))
        # The alias may name a plugin from this checkout, which may add flavors.
        for options in ({"present": ("gradlew", "buildSrc")},
                        {"extra": {"settings.gradle": "includeBuild 'logic'\ninclude ':mobile'"}}):
            self.assertWithheld(android(body, head=alias, variant="debug", **options), "version_catalog", ("variants",))
        local = PLUGIN + "apply plugin: 'team.conventions'\n"
        self.assertEqual(reasons(android(body, head=local, variant="debug")), {"other_plugin"})
        self.assertWithheld(android(body, head=local, variant="debug", present=("gradlew", "buildSrc")),
                            "project_plugin", ("variants",))
        for unknown in (alias, "plugins { id(pluginName) }\n", "apply plugin: 'team.conventions'\n"):
            with self.subTest(head=unknown):
                report = android("namespace 'com.demo'", head=unknown, variant="debug")
                self.assertIn("application_plugin_unknown", reasons(report))
                self.assertEqual((report["candidates"], report["selection"]["status"]), ([], "incomplete"))
                self.assertEqual(report["other_modules"][0]["kind"], "unknown")

    def test_generated_expo_scripts_use_only_checked_plugins(self):
        extra = {"settings.gradle": "pluginManagement {\n def path = new File('x').absolutePath\n includeBuild(path)\n}\n"
                                    "plugins {\n id('com.facebook.react.settings')\n id('expo-autolinking-settings')\n}\n"
                                    "include ':mobile'\nincludeBuild(expoAutolinking.reactNativeGradlePlugin)\n",
                 "build.gradle": "apply plugin: 'expo-root-project'\napply plugin: 'com.facebook.react.rootproject'\n"}
        head = "apply plugin: 'com.android.application'\napply plugin: 'org.jetbrains.kotlin.android'\napply plugin: 'com.facebook.react'\n"
        report = android(BASE, head=head, extra=extra, variant="debug")
        self.assertEqual((report["outcome"], report["review"]), ("passed", []))

    def test_a_module_that_may_be_a_library_is_not_an_app(self):
        head = ("if (single) {\n apply plugin: 'com.android.application'\n} else {\n apply plugin: 'com.android.library'\n}\n")
        report = android(BASE, head=head, variant="debug")
        self.assertEqual((report["candidates"], report["selection"]["status"]), ([], "incomplete"))
        self.assertIn("application_plugin_unknown", reasons(report))

    def test_build_code_in_the_checkout_is_listed(self):
        report = android(BASE, present=("gradlew", "buildSrc"), variant="debug")
        self.assertEqual((report["outcome"], reasons(report)), ("passed", {"project_build_code"}))
        self.assertEqual(report["profile"]["review"], ["project_build_code"])

    def test_a_plugin_that_is_only_declared_does_not_make_an_app(self):
        for tail in ("version '8.9.1' apply false", "version '8.9.1' apply(false)"):
            report = android("namespace 'com.demo'", head=f"plugins {{ id 'com.android.application' {tail} }}\n")
            self.assertEqual(report["candidates"], [])

    def test_parents_and_siblings_can_change_an_app(self):
        app = {"settings.gradle": "include ':apps:phone'\n", "apps/phone/build.gradle": PLUGIN + f"android {{\n{BASE}}}\n",
               "apps/phone/src/main/AndroidManifest.xml": HOME, "mobile/build.gradle": None}
        change = "android { defaultConfig { applicationIdSuffix '.corp' } }"
        cases = [  # (extra files, reason)
            ({"apps/build.gradle": f"subprojects {{ {change} }}"}, "declared_elsewhere"),
            ({"apps/build.gradle": "apply from: 'children.gradle'"}, "included_script"),
            ({"settings.gradle": "include ':apps', ':apps:phone'\n", "apps/build.gradle": f"subprojects {{ {change} }}"},
             "declared_elsewhere"),
        ]
        library = "plugins { id 'com.android.library' }\n"
        for text in (f"project(':apps:phone') {{ {change} }}", f"rootProject.subprojects {{ {change} }}",
                     f"configure(project(':apps:phone')) {{ {change} }}", f"def app = project(':apps:phone')\napp.{change[:-2]}}}",
                     f"gradle.projectsEvaluated {{ rootProject.allprojects {{ {change} }} }}",
                     f"dependencies {{ project(':apps:phone') {{ {change} }} }}",
                     "project(':apps:phone') { android { productFlavors { free { } } } }"):
            cases.append(({"settings.gradle": "include ':apps:phone', ':core'\n", "core/build.gradle": library + text},
                          "declared_elsewhere"))
        for extra, reason in cases:
            with self.subTest(extra=extra):
                self.assertWithheld(android("", extra={**app, **extra}, variant="debug"), reason)
        # A library that configures only itself says nothing about the app.
        own = library + ("android { namespace 'com.core'; defaultConfig { consumerProguardFiles 'x' }\nbuildTypes { create(name) { } } }\n"
                         "dependencies { implementation project(':other') }\ndef sdk = rootProject.ext.sdk\n")
        report = android("", extra={**app, "settings.gradle": "include ':apps:phone', ':core'\n", "core/build.gradle": own},
                         variant="debug")
        self.assertEqual((report["outcome"], ids(report)["debug"]), ("passed", "com.demo"))
        # The root project can be the app that a library changes.
        root = {"build.gradle": PLUGIN + f"android {{\n{BASE}}}\n", "src/main/AndroidManifest.xml": HOME, "mobile/build.gradle": None,
                "settings.gradle": "include ':core'\n", "core/build.gradle": library + f"rootProject.{change}"}
        self.assertWithheld(android("", extra=root, variant="debug"), "declared_elsewhere")
        # A parent that is an app itself is a second match, not a silent one.
        report = android("", extra={**app, "apps/build.gradle": PLUGIN + "android { namespace 'com.apps' }",
                                    "apps/src/main/AndroidManifest.xml": HOME}, variant="debug")
        self.assertEqual(report["selection"]["status"], "ambiguous")
        # Gradle does not need a script for a parent that is only a folder.
        self.assertEqual(android("", extra=app, variant="debug")["outcome"], "passed")

    def test_plugins_of_the_checkout_and_of_the_settings_script(self):
        settings = "plugins { id 'acme.settings' }\ninclude ':mobile'\n"
        self.assertWithheld(android(BASE, extra={"settings.gradle": "pluginManagement { includeBuild('logic') }\n" + settings},
                                    variant="debug"), "project_plugin", ("variants",))
        listed = android(BASE, extra={"settings.gradle": settings}, variant="debug")
        self.assertEqual((listed["outcome"], reasons(listed)), ("passed", {"other_plugin"}))
        for name in ("kotlin-android-conventions", "kotlin-app"):
            head = PLUGIN + f"apply plugin: '{name}'\n"
            self.assertWithheld(android(BASE, head=head, variant="debug", present=("gradlew", "buildSrc")),
                                "project_plugin", ("variants",))
        head = PLUGIN + "".join(f"apply plugin: '{name}'\n" for name in ("kotlin-android", "kotlin-kapt", "kotlin-parcelize"))
        self.assertEqual(android(BASE, head=head, variant="debug")["review"], [])

    def test_another_module_that_may_build_an_app_blocks_the_choice(self):
        alias = "plugins { alias(libs.plugins.android.application) }\n"
        for text in ("apply from: rootProject.file('gradle/android-app.gradle')",
                     alias + "extensions.configure<ApplicationExtension> { namespace = \"com.x\" }",
                     alias + "if (x) {\n android { namespace 'com.x' }\n}",
                     "plugins { alias(libs.plugins.acme.app) }\nextensions.configure<ApplicationExtension> { }",
                     "plugins { alias(libs.plugins.acme.app) }\nconfigure<BaseAppModuleExtension> { }",
                     "plugins { alias(libs.plugins.androidApplication) }", "plugins { id('com.company.android-app') version '2' }",
                     "plugins { id 'com.example.app' }\nextensions.configure('android') { }"):
            files = {"settings.gradle": "include ':mobile', ':other'", "other/build.gradle": text}
            with self.subTest(text=text):
                report = android(BASE, extra=files, variant="debug")
                self.assertEqual((report["selection"]["status"], [item["kind"] for item in report["other_modules"]]),
                                 ("incomplete", ["unknown"]))
                self.assertEqual(android(BASE, extra=files, variant="debug", module=":mobile")["outcome"], "passed")
                self.assertEqual(android(BASE, extra=files, variant="debug", module=":other")["selection"]["status"], "incomplete")
        # These surely build no app.
        for text in ("plugins { alias(libs.plugins.kotlin.jvm) }", "plugins { id 'com.android.library' }\napply from: '../publish.gradle'"):
            files = {"settings.gradle": "include ':mobile', ':other'", "other/build.gradle": text}
            with self.subTest(text=text):
                self.assertEqual(android(BASE, extra=files, variant="debug")["outcome"], "passed")

        # A plugin that was not checked is listed, whatever its module builds.
        for text, reason in (("plugins { alias(libs.plugins.acme.app) }", "version_catalog"), ("plugins { id 'com.company.app' }", "other_plugin")):
            report = android(BASE, extra={"settings.gradle": "include ':mobile', ':other'", "other/build.gradle": text}, variant="debug")
            with self.subTest(text=text):
                self.assertEqual((report["outcome"], [(item["module"], item["reason"], item["withholds"]) for item in report["review"]]),
                                 ("passed", [(":other", reason, [])]))

    def test_kotlins_own_apply_is_not_an_included_script(self):
        def kotlin(tail):
            return android('namespace = "com.demo"\ndefaultConfig { applicationId = "com.demo" }',
                           head='plugins { id("com.android.application") }\n', tail=tail, kotlin=True, variant="debug")

        for tail in ('create<MavenPublication>("release").apply { from(components["release"]) }', 'tasks.jar.apply { from("raw") }',
                     'tasks.named<Copy>("raw").get().apply { from("raw") }',
                     'publishing.apply { publications { create<MavenPublication>("x") { from(components["release"]) } } }',
                     'tasks.apply { register<Copy>("raw") { from("raw") } }', 'distributions.apply { main { contents { from("raw") } } }',
                     '(project.tasks.getByName("raw") as Copy).apply { from("raw") }', 'copySpec(project).apply { from("raw") }',
                     "copySpec(project).apply { from(shared) }", 'tasks.register<Copy>("raw") { into("x") }.apply { from("raw") }'):
            with self.subTest(tail=tail):
                self.assertEqual((kotlin(tail)["outcome"], kotlin(tail)["review"]), ("passed", []))
        for tail in ('apply { from("more.gradle") }', 'project.apply { from("more.gradle") }', 'rootProject.apply { from("more.gradle") }',
                     'project(":mobile").apply { from("more.gradle") }', 'getProject().apply { from("more.gradle") }',
                     'val p = project.apply { from("more.gradle") }', 'project?.apply { from("more.gradle") }',
                     'this.project.apply { from("more.gradle") }', 'apply(mapOf("from" to "more.gradle"))',
                     'apply { this.from("more.gradle") }', 'project.apply(mapOf("from" to "more.gradle"))',
                     'if (x) apply(mapOf("from" to "more.gradle"))', 'when (x) { 1 -> apply(mapOf("from" to "more.gradle")) }',
                     'this.apply(mapOf("from" to "more.gradle"))', 'sub.apply { if (x) { from("more.gradle") } }',
                     'sub.apply { listOf("a.gradle").forEach { from(it) } }', 'apply { with(x) { from("more.gradle") } }',
                     'sub.apply(mapOf("from" to "more.gradle"))', 'if (x) apply { from("more.gradle") }',
                     'val p = apply { from("more.gradle") }', 'sub.apply { with(y) { from("more.gradle") } }', 'when (x) { 1 -> apply { with(y) { from("more.gradle") } } }',
                     *(f'{project}.apply {{ with(x) {{ from("more.gradle") }} }}' for project in (
                         "project", "rootProject", "this", 'project(":mobile")', 'findProject(":mobile")?', "(project)", "(this as Project)",
                         "requireNotNull(project)", 'requireNotNull(findProject(":mobile"))', 'evaluationDependsOn(":mobile")', "(rootProject)")),
                     # The name of the script is computed, so only the receiver tells.
                     *(f"{project}.apply {{ from(shared) }}" for project in (
                         'findProject(":mobile")?', "(project)", "(this as Project)", "requireNotNull(project)", 'evaluationDependsOn(":mobile")', 'requireNotNull(project) { "msg" }')),
                     'lookup(":mobile").apply { from("more.gradle") }', 'lookup(":mobile").apply { from("more.gradle.kts") }'):
            with self.subTest(tail=tail):
                self.assertIn("included_script", reasons(kotlin(tail)))
        # Groovy has no apply { } of its own.
        for tail in ("project.owner.apply { from 'more.gradle' }", "apply to: project, from: 'more.gradle'",
                     "apply { ['a.gradle'].each { from it } }", "if (x) apply([from: 'more.gradle'])", "this.apply([from: 'more.gradle'])",
                     "if (x) apply from: 'more.gradle'", "project.owner.apply { files.eachFile { from it } }"):
            with self.subTest(tail=tail):
                self.assertWithheld(android(BASE, tail=tail, variant="debug"), "included_script", ("variants",))

    def test_a_plugin_from_a_map_is_listed_wherever_it_is_applied(self):
        for tail in ("apply([plugin: 'team.flavors'])", "if (x) apply([plugin: 'team.flavors'])", "sub.apply([plugin: 'team.flavors'])",
                     "apply(common)", "project.apply(common)"):
            with self.subTest(tail=tail):
                self.assertIn("computed_value", reasons(android(BASE, tail=tail, variant="debug")))

    def test_a_plugin_class_that_is_applied_after_a_condition_is_not_missed(self):
        def outcome(tail, kotlin=True):
            body, head = ('namespace = "com.demo"\ndefaultConfig { applicationId = "com.demo" }',
                          'plugins { id("com.android.application") }\n') if kotlin else (BASE, PLUGIN)
            return android(body, head=head, tail=tail, kotlin=kotlin, variant="debug", present=("gradlew", "buildSrc"))

        for tail in ("apply<DevPlugin>()", "if (ci) apply<DevPlugin>()", "val p = apply<DevPlugin>()", "when { ci -> apply<DevPlugin>() }",
                     "if (ci) this.apply<DevPlugin>()", "this.apply<DevPlugin>()", "if (ci) project.apply<DevPlugin>()", "sub.apply<DevPlugin>()",
                     "if (ci) { apply<DevPlugin>() }", "if (ci) apply(common)", "this.apply(common)",
                     'apply { if (ci) plugin("team.dev") }', 'apply { plugin("a.b"); if (ci) { plugin("team.dev") } }',
                     'project.apply { listOf("team.dev").forEach { plugin(it) } }', "(project).apply(common)", "(this as Project).apply(common)",
                     'findProject(":mobile")?.apply(common)', "requireNotNull(project).apply(common)",
                     "sub.apply(common)", "project!!.apply(common)", 'requireNotNull(project) { "msg" }.apply(common)',
                     "(project!!).apply(common)", "(project as Project?)?.apply(common)", 'requireNotNull(project, { "msg" }).apply(common)',
                     "project.also { println(it) }.apply(common)", "apply { type(DevPlugin::class.java) }", "apply { if (ci) type(DevPlugin::class.java) }",
                     "(project.plugins).apply(common)", "project.getPlugins().apply(DevPlugin::class.java)", "DevPlugin().apply(project)",
                     "if (ci) DevPlugin().apply(this)", 'listOf("team.dev").forEach(pluginManager::apply)', "val add = project.pluginManager::apply",
                     "DevPlugin().apply(target = project)", "fun add() { return (project).apply(common) }", "(this as PluginAware).apply(common)", "project.takeIf { ci }?.apply(common)",
                     'listOf("team.dev").forEach(::apply)'):
            with self.subTest(tail=tail):
                self.assertWithheld(outcome(tail), "computed_value", ("variants",))
        for tail in ("if (ci) apply common", "if (ci) apply(common)", "def p = apply(common)", "apply { if (ci) plugin 'team.dev' }",
                     "apply { ['team.dev'].each { plugin it } }", "apply { type DevPlugin }", "apply { it.type DevPlugin }",
                     "project.getPlugins().apply(DevPlugin)", "new DevPlugin().apply(project)", "new DevPlugin().apply project",
                     "['team.dev'].each(pluginManager.&apply)"):
            with self.subTest(tail=tail):
                self.assertWithheld(outcome(tail, kotlin=False), "computed_value", ("variants",))
        for tail in ("project.getPluginManager().apply('team.dev')", "getPluginManager().apply('team.dev')", "(project.pluginManager).apply('team.dev')"):
            with self.subTest(tail=tail):
                self.assertWithheld(outcome(tail, kotlin=False), "project_plugin", ("variants",))
        # A variable or a method with this name applies nothing.
        for tail in ("val apply = true", "println(apply)", "class DevPlugin : Plugin<Project> { override fun apply(target: Project) { } }",
                     "tasks.jar.apply(common)", "(tasks.jar).apply(common)", 'tasks.named("jar").apply(common)',
                     'tasks.jar.apply { if (ci) plugin("team.dev") }', 'kapt.apply { arguments { arg("plugin", "x") } }',
                     'extra.apply { type = "x" }', 'extra.apply { println(type) }', "tasks.jar.also { println(it) }.apply(common)",
                     'extra.apply { for (type in listOf("a")) println(type) }', "extra.apply { if (type is String) println(1) }",
                     'extra.apply { set("m", mapOf(type to "x")) }', "val t = Upper().apply(project.name)", 'Hash().apply(project.file("a.txt"))',
                     "names.map(Upper()::apply)", "val up = Upper()::apply"):
            with self.subTest(tail=tail):
                self.assertNotIn("computed_value", reasons(outcome(tail)))

        for tail in ("ext.apply { for (type in ['a']) println type }", "ext.apply { if (type instanceof String) println 1 }"):
            with self.subTest(tail=tail):
                self.assertNotIn("computed_value", reasons(outcome(tail, kotlin=False)))

    def test_ways_to_apply_something_to_a_project(self):
        def result(tail):
            return android('namespace = "com.demo"\ndefaultConfig { applicationId = "com.demo" }', head='plugins { id("com.android.application") }\n',
                           tail=tail, kotlin=True, variant="debug", present=("gradlew", "buildSrc"))

        places = ("{}", "if (x) {}", "val p = {}", "when (x) {{ 1 -> {} }}", "if (x) {{ {} }}", "x?.let {{ {} }}", "afterEvaluate {{ {} }}")
        projects = ("", "project.", "this.", "this.project.", "rootProject.", "sub.", "getProject().", 'project(":x").', 'findProject(":x")?.', "project!!.",
                    "(project).", "((project)).", "(project!!).", "(this as Project).", "(project as Project)?.", "(project as Project?)?.",
                    "requireNotNull(project).", 'requireNotNull(project) { "m" }.', 'requireNotNull(project, { "m" }).',
                    'requireNotNull(findProject(":x")).', 'checkNotNull(findProject(":x")) { "m" }.', 'evaluationDependsOn(":x").', "project.also { y(it) }.")
        forms = ("apply(common)", "apply<P>()", 'apply(plugin = "team.x")', 'apply(mapOf("plugin" to "team.x"))', 'apply(mapOf("from" to "a.gradle"))',
                 'apply { plugin("team.x") }', 'apply { if (ci) plugin("team.x") }', 'apply { listOf("team.x").forEach { plugin(it) } }',
                 "apply { type(P::class.java) }", "apply { if (ci) type(P::class.java) }", "apply { from(shared) }", 'apply { from("a.gradle") }',
                 'apply { from("a.gradle.kts") }', 'apply { with(y) { from("a.gradle") } }', 'apply { if (x) { from("a.gradle") } }',
                 "plugins.apply(common)", 'plugins.run { apply("team.x") }', 'pluginManager.apply("team.x")', "pluginManager::apply",
                 'pluginManager.also { it.apply("team.x") }', "getPlugins().apply(P::class.java)", 'getPluginManager().apply("team.x")')
        for place, project, form in itertools.product(places, projects, forms):
            report = result(place.format(project + form))
            if report["outcome"] == "passed" or not reasons(report) - {"project_build_code"}:
                self.fail(place.format(project + form))
        # Kotlin's own apply { }, and an apply(…) of something else.
        others = ("tasks.", "tasks.jar.", "(tasks.jar).", '(tasks.getByName("raw") as Copy).', 'tasks.named<Copy>("raw").get().', "(project.tasks.jar.get()).",
                  'tasks.register<Copy>("raw") { into("x") }.', "copySpec(project).", "publishing.", "distributions.")
        forms = ("apply(common)", 'apply { from("raw") }', 'apply { into("raw") }', 'apply { with(y) { from("raw") } }', 'apply { type = "x" }',
                 'apply { if (ci) plugin("team.x") }', "apply { if (ci) type(P::class.java) }", "also { y(it) }.apply(common)")
        for place, other, form in itertools.product(places, others, forms):
            self.assertEqual(reasons(result(place.format(other + form))), {"project_build_code"}, place.format(other + form))

    def test_a_script_that_is_made_to_be_slow_is_refused_soon(self):
        def outcome(tail):
            return android(BASE, tail=tail, variant="debug", present=("gradlew", "buildSrc"))

        self.assertIn("included_script", reasons(outcome("(" * 60 + "project" + ")" * 60 + ".apply { from(shared) }")))
        started = time.monotonic()
        for tail in ("(" * 60_000 + "project" + ")" * 60_000 + ".apply(common)", "[" * 60_000 + "]" * 60_000):
            self.assertWithheld(outcome(tail), "build_script_syntax", ("variants",))
        many = reasons(outcome("sub" + ".apply(x)" * 25_000))
        self.assertLessEqual({"computed_value", "included_script"}, many)
        # Many calls and deep brackets together, inside each limit on its own.
        for tail in ("(" * 63 + "project" + "!" * 80_000 + ")" * 63 + ".apply { }" * 100, ("(" * 60 + "x" + ")" * 60 + ".apply { }" * 90 + "\n") * 200,
                     ("sub" + ".apply { }" * 15 + ".apply { ") * 55 + "a b\n" * 55_000 + "}" * 55):
            self.assertLessEqual({"computed_value", "included_script"}, reasons(outcome(tail)))
        for tail in ("project" + "!" * 200_000 + ".apply(common)", "(project)" * 25_000 + ".apply(common)"):
            self.assertIn("computed_value", reasons(outcome(tail)))
        self.assertLess(time.monotonic() - started, 20)

    def test_plugins_applied_through_the_project(self):
        for tail in ("project.apply { plugin 'team.flavors' }", "project.apply plugin: 'team.flavors'"):
            with self.subTest(tail=tail):
                self.assertWithheld(android(BASE, tail=tail, variant="debug", present=("gradlew", "buildSrc")), "project_plugin",
                                    ("variants",))
        for name in ("project", "rootProject"):
            self.assertIn("computed_value", reasons(android(BASE, tail=name + ".apply(options)", variant="debug")))

    def test_flavors_that_are_reached_through_a_reference(self):
        for tail in ("def f = android.productFlavors\nf.create('free') { }", "with(android.productFlavors) { create('free') }",
                     "addTiers(android.productFlavors)", "configure(android.buildTypes) { create('extra') }",
                     "def all = [android.buildTypes, 1]", "android.property('productFlavors').create('free')",
                     "def names = android.flavorDimensions\nnames.add('tier')"):
            with self.subTest(tail=tail):
                self.assertWithheld(android(BASE, tail=tail, variant="debug"), "declared_elsewhere", ("variants",))
        # The flavors of this dimension are declared somewhere else.
        self.assertWithheld(android(BASE + "flavorDimensions 'tier'", variant="debug"), "flavor_dimension", ("variants",))

    def test_root_scripts_can_change_every_module(self):
        for text, reason in (("subprojects { android { defaultConfig { applicationIdSuffix '.all' } } }", "declared_elsewhere"),
                             ("apply from: 'shared.gradle'", "included_script"),
                             ("rootProject.apply { from(\"shared.gradle\") }", "included_script"),
                             ("subprojects { afterEvaluate { android { buildTypes { extra { } } } } }", "declared_elsewhere"),
                             ("allprojects {", "build_script_syntax")):
            with self.subTest(text=text):
                report = android(BASE, extra={"build.gradle": text}, variant="debug")
                self.assertWithheld(report, reason)
                self.assertEqual(report["other_modules"], [])  # The root project itself is not reported as a second app.
        harmless = "plugins { id 'com.android.application' version '8.9.1' apply false }\nsubprojects { repositories { google() } }"
        self.assertEqual(android(BASE, extra={"build.gradle": harmless}, variant="debug")["outcome"], "passed")

    def test_review_text_never_repeats_the_expression(self):
        report = android("namespace 'com.demo'\ndefaultConfig { applicationId readSecret('hunter2') }")
        self.assertNotIn("hunter2", json.dumps(report))
        self.assertTrue(all(item["detail"] == REASONS[item["reason"]] for item in report["review"]))


class SettingsTests(unittest.TestCase):
    MODULE = PLUGIN + "android { namespace 'com.demo'; defaultConfig { applicationId 'com.demo' } }"

    def profile(self, settings, files=None, **options):
        files = {"mobile/build.gradle": self.MODULE, "mobile/src/main/AndroidManifest.xml": HOME} if files is None else files
        return evaluate(request({"settings.gradle": settings, **files}, variant="debug", **options))

    def test_module_paths(self):
        moved = {"x/y/build.gradle": self.MODULE, "x/y/src/main/AndroidManifest.xml": HOME}
        for settings, files, module in (
                ("include ':x:y'", moved, ":x:y"), ("include 'x:y'", moved, ":x:y"),
                ("include ':a',\n    ':mobile'\nproject(':a').projectDir = new File(rootDir, 'x/y')", moved, ":a"),
                ("include ':a'\nproject(':a').projectDir = file('./x/y')", moved, ":a"),
                ("include ':a'\nproject(':a').projectDir = new File(rootProject.projectDir, 'x/y')", moved, ":a")):
            with self.subTest(settings=settings):
                report = self.profile(settings, files, module=module)
                self.assertEqual(report["profile"]["build_args"], ["./gradlew", f"{module}:assembleDebug"])

    def test_a_root_module_and_a_missing_settings_file(self):
        files = {"build.gradle": self.MODULE, "src/main/AndroidManifest.xml": HOME}
        self.assertEqual(self.profile("", files)["profile"]["build_args"], ["./gradlew", ":assembleDebug"])
        report = evaluate(request(files, variant="debug"))
        self.assertEqual((report["profile"]["module"], report["profile"]["cwd"]), (":", "."))

    def test_conditional_module_keeps_its_id_but_gets_no_command(self):
        report = self.profile("if (flag) { include ':mobile' }")
        self.assertEqual(ids(report)["debug"], "com.demo")
        self.assertEqual((report["candidates"][0]["build_args"], report["selection"]["status"]), (None, "unresolved"))
        self.assertIn("conditional_include", reasons(report))

    def test_modules_that_cannot_be_located(self):
        for settings, reason in (("include ':mobile'\nnames.each { include it }", "computed_include"),
                                 ("include ':mobile'\nproject(':mobile').projectDir = locate()", "project_dir"),
                                 ("include ':mobile'\nproject(':mobile').name = 'phone'", "project_dir"),
                                 ("include ':mobile'\nrootProject.children.each { it.name = 'x' + it.name }", "project_dir"),
                                 ("include ':mobile'\nrootProject.buildFileName = 'main.gradle'", "project_dir"),
                                 ("include ':a:mobile'\nproject(':a').projectDir = file('mobile')", "project_dir"),
                                 ("include ':mobile', ':gone'", "module_not_found"),
                                 ("include ':mobile'\napply from: 'more.gradle'", "included_script"),
                                 ("include ':mobile'\nproject(':mobile').projectDir = file('../other')", "outside_root"),
                                 ("include ':mobile", "build_script_syntax")):
            with self.subTest(settings=settings):
                report = self.profile(settings)
                self.assertIn(reason, reasons(report))
                self.assertNotEqual(report["outcome"], "passed")

    def test_unlisted_build_file_and_missing_wrapper_are_visible(self):
        report = self.profile("rootProject.name = 'x'")
        self.assertEqual((report["candidates"], reasons(report)), ([], {"not_included"}))
        report = self.profile("include ':mobile'", present=())
        self.assertEqual((report["candidates"][0]["build_args"], reasons(report)), (None, {"wrapper_missing"}))

    def test_two_scripts_for_one_module(self):
        files = {"mobile/build.gradle": self.MODULE, "mobile/build.gradle.kts": "", "mobile/src/main/AndroidManifest.xml": HOME}
        self.assertIn("two_build_files", reasons(self.profile("include ':mobile'", files)))


class ManifestTests(unittest.TestCase):
    def launch(self, main, **overlays):
        extra = {"mobile/src/main/AndroidManifest.xml": main}
        extra.update({f"mobile/src/{name}/AndroidManifest.xml": text for name, text in overlays.items()})
        return android(BASE, extra=extra, variant="debug")

    def test_activity_names(self):
        for name, full in ((".Home", "com.demo.code.Home"), ("Home", "com.demo.code.Home"), ("org.other.Home", "org.other.Home")):
            report = self.launch(manifest(f'<activity android:name="{name}">{LAUNCHER}</activity>'))
            self.assertEqual(report["profile"]["launch_component"], f"com.demo/{full}")

    def test_disabled_activity_leaves_the_enabled_alias(self):
        report = self.launch(manifest(
            f'<activity android:name=".Home" android:enabled="false">{LAUNCHER}</activity>'
            f'<activity-alias android:name=".Entry" android:targetActivity=".Home">{LAUNCHER}</activity-alias>'))
        self.assertEqual(report["profile"]["activities"],
                         [{"name": "com.demo.code.Entry", "alias_of": "com.demo.code.Home"}])

    def test_unclear_launch_activity_goes_to_review(self):
        split = ('<activity android:name=".Home"><intent-filter><action android:name="android.intent.action.MAIN"/></intent-filter>'
                 '<intent-filter><category android:name="android.intent.category.LAUNCHER"/></intent-filter></activity>')
        activity = f'<activity android:name=".Home">{LAUNCHER}</activity>'
        for reason, text in (
                ("manifest_placeholder", manifest(f'<activity android:name="${{entry}}.Home">{LAUNCHER}</activity>')),
                ("manifest_placeholder", manifest(f'<activity-alias android:name=".E" android:targetActivity="${{t}}">{LAUNCHER}</activity-alias>')),
                ("manifest_value", manifest(f'<activity android:name=".Home" android:enabled="@bool/on">{LAUNCHER}</activity>')),
                ("manifest_value", HOME.replace("<application>", '<application android:enabled="false">')),
                ("several_launchers", manifest(activity + activity.replace("Home", "Other"))),
                ("no_launcher", manifest(split)), ("no_launcher", manifest("")),
                ("manifest_unreadable", "<manifest>"), ("manifest_unreadable", '<!DOCTYPE a [<!ENTITY b "c">]>' + HOME),
                ("manifest_missing", None)):
            with self.subTest(reason=reason, text=text):
                report = self.launch(text)
                self.assertEqual(reasons(report), {reason})
                self.assertEqual({item["launch_component"] for item in report["candidates"]}, {None})
                self.assertEqual(ids(report), {"debug": "com.demo", "release": "com.demo"})
                self.assertEqual(report["outcome"], "inconclusive")

    def test_variant_manifests(self):
        plain = manifest('<activity android:name="org.tool.Settings"/>')
        self.assertEqual(self.launch(HOME, debug=plain)["outcome"], "passed")
        for overlay in (manifest(f'<activity android:name=".Extra">{LAUNCHER}</activity>'),
                        manifest('<activity android:name="com.demo.code.Home" android:enabled="false"/>'),
                        manifest('<activity android:name=".Other" tools:node="removeAll"/>'),
                        manifest('<activity android:name="${name}"/>'), "<broken"):
            with self.subTest(overlay=overlay):
                report = self.launch(HOME, debug=overlay)
                self.assertEqual({item["variant"]: item["launch_component"] for item in report["candidates"]},
                                 {"debug": None, "release": "com.demo/com.demo.code.Home"})

    def test_a_moved_manifest_or_computed_namespace_withholds_the_activity(self):
        for body in ("sourceSets { main { manifest.srcFile 'other/AndroidManifest.xml' } }", "namespace name",
                     "sourceSets { main.root = 'legacy' }", "sourceSets { main { root = 'legacy' } }",
                     "sourceSets.main.root = file('legacy')", "sourceSets { main { setRoot 'legacy' } }",
                     "androidComponents { onVariants(selector().all()) { it.sources.manifests.addStaticManifestFile('x.xml') } }",
                     "androidComponents { onVariants(any) { it.artifacts.use(t).with(a).toTransform(SingleArtifact.MERGED_MANIFEST) } }"):
            report = android(BASE + body, variant="debug")
            self.assertEqual((report["candidates"][0]["launch_component"], report["outcome"]), (None, "inconclusive"))
            self.assertEqual(ids(report)["debug"], "com.demo")


class PackageTests(unittest.TestCase):
    def expo(self, app='{"expo": {"android": {"package": "com.demo"}}}', package='{"dependencies": {"expo": "1"}}', **options):
        files = {"app.json": app, "package.json": package, **options.pop("files", {})}
        return evaluate(request({key: value for key, value in files.items() if value is not None}, **options))

    def test_expo_without_a_native_project_is_a_reviewed_candidate(self):
        report = self.expo(variant="debug")
        candidate, = report["candidates"]
        self.assertEqual((candidate["application_id"], candidate["variant"], candidate["build_args"], candidate["status"]),
                         ("com.demo", None, None, "review"))
        self.assertEqual((reasons(report), report["outcome"]), ({"native_project_not_generated"}, "inconclusive"))
        self.assertEqual(report["selection"]["status"], "incomplete")

    def test_expo_id_that_is_not_fixed(self):
        for options, reason in (({"present": ("app.config.js",)}, "dynamic_app_config"),
                                ({"present": ("app.config.ts",), "app": None}, "dynamic_app_config"),
                                ({"app": '{"expo": {}}'}, "package_not_declared"),
                                ({"app": '{"expo": {"android": {"package": "demo"}}}'}, "invalid_application_id"),
                                ({"app": '{"expo": {}, "expo": {}}'}, "invalid_json")):
            with self.subTest(options=options):
                report = self.expo(**options)
                self.assertIn(reason, reasons(report))
                self.assertEqual(report["application_ids"], [])

    def test_a_shared_expo_dependency_alone_is_not_an_app(self):
        report = self.expo(app=None)
        self.assertEqual((report["candidates"], report["review"]), ([], []))
        hidden = self.expo(app=None, skipped=[("app.json", "symlink")])
        self.assertEqual((hidden["application_ids"], hidden["outcome"]), ([], "inconclusive"))
        self.assertIn("not_read", reasons(hidden))

    def test_expo_and_gradle_disagree(self):
        files = {"android/settings.gradle": "include ':mobile'", "android/mobile/build.gradle": SettingsTests.MODULE,
                 "android/mobile/src/main/AndroidManifest.xml": HOME}
        same = self.expo(files=files, present=("android/gradlew",), variant="debug")
        self.assertEqual((same["outcome"], same["review"], same["profile"]["cwd"]), ("passed", [], "android"))
        other = self.expo(app='{"expo": {"android": {"package": "com.other"}}}', files=files,
                          present=("android/gradlew",), variant="debug")
        self.assertEqual(reasons(other), {"expo_gradle_mismatch"})
        self.assertEqual(other["profile"]["application_id"], "com.demo")

    def test_scripts(self):
        def scripts(package, *present):
            return evaluate(request({"web/package.json": json.dumps(package)}, present=present))
        report = scripts({"packageManager": "pnpm@9.1.0", "scripts": {"e2e:ci": "run; rm -rf /"}}, "web/yarn.lock")
        self.assertEqual(report["scripts"], [{"file": "web/package.json", "cwd": "web", "name": "e2e:ci",
                                              "command": "run; rm -rf /", "args": ["pnpm", "run", "e2e:ci"]}])
        for package, present in (({"scripts": {"test": "x"}}, ()), ({"scripts": {"test": "x"}}, ("web/yarn.lock", "web/bun.lock")),
                                 ({"packageManager": "./tool", "scripts": {"test": "x"}}, ("web/yarn.lock",)),
                                 ({"packageManager": "npm@1", "scripts": {"--prefix=/": "x"}}, ())):
            with self.subTest(package=package):
                report = scripts(package, *present)
                self.assertIsNone(report["scripts"][0]["args"])
                self.assertEqual(len(report["review"]), 1)
        for secret in ("API_TOKEN=abc123 node run.js", "curl -H 'Authorization: Bearer abc.def.ghi' x", "x ghp_0123456789abcdef",
                       "curl -u me:hunter2 https://example.org", "curl --user me:hunter2 x", "KEYSTORE_PWD=hunter2 ./sign",
                       "PRIVATE_KEY=hunter2 ./sign", "ACCESS_KEY=hunter2 x", "SIGNING_KEY=hunter2 x", "tool --password " + "hunter2",
                       "x glpat-" + "0123456789abcdefghij", "x npm_" + "0123456789abcdefghij", "git clone https://me:hunter2@example.org/x"):
            report = scripts({"packageManager": "npm@1", "scripts": {"up": secret}})
            self.assertEqual((report["scripts"][0]["command"], reasons(report)), (None, {"credential_like_value"}))
        self.assertEqual(reasons(scripts({"scripts": ["x"]})), {"invalid_json"})
        for options in ("jarsigner -storepass {0} -keypass {0} app.jar x", "sshpass -p '{0}' ssh host", "tool --pass {0}",
                        "curl --basic-auth admin:{0} x", "http --auth me:{0} x", "docker login -u me -p {0}", "tool --pwd={0}",
                        "npm config set //registry.example.org/:_authToken {0}"):
            report = scripts({"packageManager": "npm@1", "scripts": {"up": options.format("hunter2")}})
            self.assertEqual((report["scripts"][0]["command"], reasons(report)), (None, {"credential_like_value"}), options)
        for command in ("jest --passWithNoTests src", "npm run auth server", "node author.js: x", "tsc -u a",
                        "docker run -u 1000:1000 -p 80:80 image", "npm run pass through", "npm run login && serve -s -l 80"):
            report = scripts({"packageManager": "npm@1", "scripts": {"test": command}})
            self.assertEqual((report["scripts"][0]["command"], report["review"]), (command, []))

    def test_odd_package_files_do_not_stop_the_command_or_slow_it_down(self):
        report = evaluate(request({"package.json": '{"scripts": {"a": "\\ud800"}}', "web/package.json": "[" * 5000}))
        self.assertEqual([item["reason"] for item in report["review"]], ["invalid_json", "invalid_json"])
        json.dumps(report, ensure_ascii=False).encode()
        started = time.process_time()
        for part in ("auth", "token-", "://a:", "-u a:", "password "):
            evaluate(request({"package.json": json.dumps({"scripts": {"a": part * (200_000 // len(part))}})}))
        self.assertLess(time.process_time() - started, 5)


class LoaderTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.outside = Path(directory.name)
        self.root = self.outside / "checkout"
        shutil.copytree(ADOPTION / "project-profile-gradle", self.root)

    def test_secrets_and_generated_trees_are_not_read(self):
        for path in ("local.properties", "gradle.properties", ".env", ".hidden/build.gradle", "node_modules/x/package.json",
                     "clients/handheld/build/generated/AndroidManifest.xml", "Pods/x/app.json", "clients/key.jks"):
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("TOP-SECRET")
        loaded = load_request(self.root)
        self.assertNotIn("TOP-SECRET", json.dumps(loaded))
        self.assertEqual(loaded["files"], load_request(ADOPTION / "project-profile-gradle")["files"])

    def test_a_gradle_project_below_a_source_folder_is_still_seen(self):
        (self.root / "src/apps/tv").mkdir(parents=True)
        (self.root / "src/apps/tv/build.gradle").write_text(PLUGIN)
        code = self.root / "clients/handheld/src/main/java/app"
        code.mkdir(parents=True)
        (code / "package.json").write_text("{}")
        report = evaluate(load_request(self.root))
        self.assertEqual([item["file"] for item in report["review"]], ["src/apps/tv/build.gradle"])
        self.assertNotIn("clients/handheld/src/main/java/app/package.json", report["inputs"])

    def test_a_flavor_named_like_a_generated_folder_keeps_its_manifest(self):
        for name in ("target", "out", "build", "dist"):
            folder = self.root / "clients/handheld/src" / name
            folder.mkdir()
            (folder / "AndroidManifest.xml").write_text(HOME)
            self.assertIn(f"clients/handheld/src/{name}/AndroidManifest.xml", load_request(self.root)["files"])

    def test_links_are_skipped_and_reported(self):
        flavor = self.root / "clients/handheld/src/trial"
        elsewhere = self.outside / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "AndroidManifest.xml").write_text(HOME)
        flavor.symlink_to(elsewhere)
        (self.root / "loop").symlink_to(self.root)
        report = evaluate(load_request(self.root, variant="northTrialDebug"))
        self.assertEqual({item["file"] for item in report["review"] if item["reason"] == "not_read"},
                         {"loop", "clients/handheld/src/trial"})
        self.assertEqual({item["variant"] for item in report["candidates"] if item["launch_component"] is None},
                         {"northTrialDebug", "northTrialRelease", "southTrialDebug", "southTrialRelease"})
        self.assertEqual(report["selection"]["status"], "unresolved")

        script = self.root / "clients/handheld/build.gradle.kts"
        script.rename(self.outside / "build.gradle.kts")
        script.symlink_to(self.outside / "build.gradle.kts")
        report = evaluate(load_request(self.root, variant="northTrialDebug"))
        self.assertEqual((report["candidates"], report["selection"]["status"]), ([], "incomplete"))

        with self.assertRaises(ValueError):
            load_request(self.root / "loop")

    def test_linked_settings_and_wrapper(self):
        for name, reason, field in (("gradlew", "wrapper_missing", "build_args"), ("settings.gradle.kts", "not_read", "variant")):
            (self.root / name).rename(self.outside / name)
            (self.root / name).symlink_to(self.outside / name)
            loaded = load_request(self.root, variant="northTrialDebug")
            self.assertIn({"path": name, "reason": "symlink"}, loaded["skipped"])
            report = evaluate(loaded)
            self.assertIn((name, reason), {(item["file"], item["reason"]) for item in report["review"] if field in item["withholds"]})
            self.assertNotEqual(report["outcome"], "passed")

    def test_unreadable_files_are_reported(self):
        (self.root / "clients/handheld/build.gradle.kts").write_bytes(b"\xff\xfe")
        os.mkfifo(self.root / "package.json")
        report = evaluate(load_request(self.root, variant="northLiveDebug"))
        self.assertEqual({item["file"] for item in report["review"] if item["reason"] == "not_read"},
                         {"clients/handheld/build.gradle.kts", "package.json"})
        self.assertEqual(report["selection"]["status"], "incomplete")

    def test_bounds(self):
        with patch.object(project_profile, "MAX_FILE_BYTES", 64):
            self.assertIn({"path": "clients/handheld/build.gradle.kts", "reason": "unreadable"},
                          load_request(self.root)["skipped"])
        for name in ("MAX_FILES", "MAX_ENTRIES", "MAX_TOTAL_BYTES"):
            with self.subTest(limit=name), patch.object(project_profile, name, 2), self.assertRaises(ValueError):
                load_request(self.root)
        with patch.object(project_profile, "MAX_DEPTH", 1):
            report = evaluate(load_request(self.root, variant="northLiveDebug"))
        self.assertIn({"path": "clients/handheld", "reason": "too_deep"}, load_request_skips(self.root, 1))
        self.assertEqual(report["selection"]["status"], "incomplete")
        with patch.object(project_profile, "MAX_VARIANTS", 3), self.assertRaises(ValueError):
            evaluate(load_request(self.root))
        with self.assertRaises(ValueError):
            load_request(self.root / "settings.gradle.kts")

    def test_saving_is_explicit_and_refuses_an_existing_file(self):
        target = self.outside / "profile.json"
        report = evaluate(load_request(self.root, variant="southLiveRelease"))
        self.assertFalse(target.exists())
        save_profile(target, report)
        saved = json.loads(target.read_text())
        self.assertEqual(saved, report["profile"])
        self.assertEqual((saved["application_id"], saved["live_execution"]), ("org.example.southparcels", "not_performed"))
        self.assertEqual(sorted(saved["inputs"]), sorted(report["inputs"]))
        before = target.read_bytes()
        with self.assertRaises(FileExistsError):
            save_profile(target, report)
        self.assertEqual(target.read_bytes(), before)
        with self.assertRaises(ValueError):
            save_profile(self.outside / "none.json", evaluate(load_request(self.root)))
        self.assertFalse((self.outside / "none.json").exists())


def load_request_skips(root, depth):
    with patch.object(project_profile, "MAX_DEPTH", depth):
        return load_request(root)["skipped"]


class RequestTests(unittest.TestCase):
    def test_malformed_requests(self):
        good = request({"build.gradle": ""})
        self.assertEqual(evaluate(good)["candidates"], [])
        frozen = copy.deepcopy(good)
        evaluate(good)
        self.assertEqual(good, frozen)
        for change in ({"schema": 2}, {"schema": True}, {"files": []}, {"files": {"../build.gradle": ""}},
                       {"files": {"notes.txt": ""}}, {"files": {"build.gradle": 1}}, {"present": ["/gradlew"]},
                       {"skipped": [{"path": "x"}]}, {"variant": ""}, {"variant": "a b"}, {"module": "mobile"},
                       {"extra": 1}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                evaluate({**good, **change})
        with self.assertRaises(ValueError):
            evaluate([])

    def test_deep_nesting_is_reported_not_a_crash(self):
        for text in ("{" * 5000, "(" * 200_000, '"${' * 5000, "a." * 100_000):
            report = evaluate(request({"build.gradle": PLUGIN + text}))
            self.assertNotEqual(report["outcome"], "passed")
            self.assertNotIn("resolved", {item["status"] for item in report["candidates"]})


if __name__ == "__main__":
    unittest.main()
