#!/usr/bin/env python3
"""Apply tracked Android settings to Tauri's generated project."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ANDROID = ROOT / "src-tauri" / "gen" / "android"
MANIFEST = ANDROID / "app" / "src" / "main" / "AndroidManifest.xml"
PROPERTIES = ANDROID / "app" / "tauri.properties"
BUILD_SRC_GRADLE = ANDROID / "buildSrc" / "build.gradle.kts"
BUILD_TASK = ANDROID / "buildSrc" / "src" / "main" / "java" / "com" / "gmail" / "solvaus" / "hybridi" / "kotlin" / "BuildTask.kt"
RUST_PLUGIN = ANDROID / "buildSrc" / "src" / "main" / "java" / "com" / "gmail" / "solvaus" / "hybridi" / "kotlin" / "RustPlugin.kt"
MAIN_ACTIVITY = ANDROID / "app" / "src" / "main" / "java" / "com" / "gmail" / "solvaus" / "hybridi" / "MainActivity.kt"
APP_GRADLE = ANDROID / "app" / "build.gradle.kts"
ROOT_GRADLE = ANDROID / "build.gradle.kts"
CONFIG = ROOT / "src-tauri" / "tauri.conf.json"
BUILD_TASK_PACKAGE = "package com.gmail.solvaus.hybridi.kotlin"

MAIN_ACTIVITY_SOURCE = '''package com.gmail.solvaus.hybridi

import android.os.Bundle
import android.view.WindowManager
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat

class MainActivity : TauriActivity() {
  override fun onCreate(savedInstanceState: Bundle?) {
    super.onCreate(savedInstanceState)
    window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
    WindowCompat.enableEdgeToEdge(window)
    hideSystemBars()
  }

  override fun onWindowFocusChanged(hasFocus: Boolean) {
    super.onWindowFocusChanged(hasFocus)
    if (hasFocus) hideSystemBars()
  }

  private fun hideSystemBars() {
    WindowInsetsControllerCompat(window, window.decorView).let { controller ->
      controller.systemBarsBehavior =
        WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
      controller.hide(WindowInsetsCompat.Type.systemBars())
    }
  }
}
'''

GULLICUBE_BUNDLE_CHECK = '''
// Check the actual bundle produced by Android Studio or the Tauri CLI.
androidComponents {
    onVariants(selector().all()) { variant ->
        if (variant.productFlavors.any { it.second in listOf("arm", "x86", "x86_64") }) return@onVariants
        val bundle = variant.artifacts.get(com.android.build.api.artifact.SingleArtifact.BUNDLE)
        val bundleTask = "bundle" + variant.name.replaceFirstChar { it.uppercase() }
        tasks.matching { it.name == bundleTask }.configureEach {
            doLast {
                val file = bundle.get().asFile
                ZipFile(file).use { zip ->
                    val entry = zip.getEntry("base/lib/arm64-v8a/libgullicube.so")
                    check(entry != null && entry.size > 0) {
                        "Gullicube is missing from $file; check the Android Rust build warnings."
                    }
                }
                logger.lifecycle("Verified arm64 Gullicube in $file")
            }
        }
    }
}
'''


def fix_build_task_package() -> None:
    if not BUILD_TASK.is_file():
        raise SystemExit(f"Generated Android Rust build task not found: {BUILD_TASK}")

    source = BUILD_TASK.read_text(encoding="utf-8")
    if not source.startswith(BUILD_TASK_PACKAGE + "\n") and not source.startswith(BUILD_TASK_PACKAGE + "\r\n"):
        if source.startswith("package "):
            raise SystemExit(f"Unexpected package declaration in {BUILD_TASK}")
        if not re.search(r"(?:abstract\s+)?class BuildTask\s*:\s*DefaultTask\(\)", source):
            raise SystemExit(f"Unrecognized generated Rust build task: {BUILD_TASK}")
        source = BUILD_TASK_PACKAGE + "\n\n" + source

    cargo_resolver = '''        val cargoHome = System.getenv("CARGO_HOME")
            ?: File(System.getProperty("user.home"), ".cargo").absolutePath
        val cargoBin = File(cargoHome, "bin")
        val executable = listOf("cargo.exe", "cargo.cmd", "cargo.bat", "cargo")
            .map { File(cargoBin, it) }
            .firstOrNull { it.isFile }
            ?.absolutePath
            ?: "cargo"'''
    executable_line = re.compile(r'(?m)^[ \t]*val executable = """.*?""";\s*$')
    if executable_line.search(source):
        source = executable_line.sub(cargo_resolver, source, count=1)
    elif 'val cargoHome = System.getenv("CARGO_HOME")' not in source:
        raise SystemExit(f"Unrecognized Cargo executable setup in {BUILD_TASK}")

    if "import java.util.Properties" not in source:
        source = source.replace("import java.io.File\n", "import java.io.File\nimport java.util.Properties\n", 1)

    host_and_ndk_bin = '''        val ndkHost = when {
            System.getProperty("os.name").startsWith("Windows", ignoreCase = true) -> "windows-x86_64"
            System.getProperty("os.name").startsWith("Mac", ignoreCase = true) -> "darwin-x86_64"
            else -> "linux-x86_64"
        }
        val androidNdkBin = androidNdk?.let {
            File(it, "toolchains/llvm/prebuilt/$ndkHost/bin")
        }'''
    ndk_declarations = '''        val androidSdk = System.getenv("ANDROID_HOME")
            ?: System.getenv("ANDROID_SDK_ROOT")
            ?: Properties().let { properties ->
                val localProperties = File(project.rootDir, "local.properties")
                if (localProperties.isFile) {
                    localProperties.inputStream().use { properties.load(it) }
                }
                properties.getProperty("sdk.dir")
            }
        val androidNdk = sequenceOf(
            System.getenv("ANDROID_NDK_HOME"),
            System.getenv("NDK_HOME"),
            System.getenv("ANDROID_NDK_ROOT")
        ).firstOrNull { !it.isNullOrBlank() } ?: androidSdk?.let { sdk ->
            File(sdk, "ndk").listFiles()
                ?.filter { it.isDirectory }
                ?.maxByOrNull { it.name }
                ?.absolutePath
        }
        val ndkHost = when {
            System.getProperty("os.name").startsWith("Windows", ignoreCase = true) -> "windows-x86_64"
            System.getProperty("os.name").startsWith("Mac", ignoreCase = true) -> "darwin-x86_64"
            else -> "linux-x86_64"
        }
        val androidNdkBin = androidNdk?.let {
            File(it, "toolchains/llvm/prebuilt/$ndkHost/bin")
        }'''
    old_ndk_bin = '''        val androidNdkBin = androidNdk?.let {
            File(it, "toolchains/llvm/prebuilt/windows-x86_64/bin")
        }'''
    if old_ndk_bin in source:
        source = source.replace(old_ndk_bin, host_and_ndk_bin, 1)
    elif 'val androidNdkBin = androidNdk?.let {' not in source:
        run_function = source.find("    fun runTauriCli(executable: String) {")
        args_line = re.search(r'(?m)^([ \t]*)val args = .*$', source[run_function:]) if run_function >= 0 else None
        if not args_line:
            raise SystemExit(f"Unrecognized Tauri CLI args in {BUILD_TASK}")
        insert_at = run_function + args_line.end()
        source = source[:insert_at] + "\n\n" + ndk_declarations + source[insert_at:]

    if 'environment("ANDROID_NDK_HOME", androidNdk)' not in source:
        exec_block = re.search(r'(?m)^([ \t]*)(?:project\.exec|execOperations\.exec)\s*\{\s*$', source)
        workdir = (
            re.search(
                r'(?m)^([ \t]*)workingDir\(File\((?:project\.projectDir|projectDir), rootDirRel\)\)',
                source[exec_block.end():],
            )
            if exec_block
            else None
        )
        if not exec_block or not workdir:
            raise SystemExit(f"Unrecognized Rust build process setup in {BUILD_TASK}")
        indent = workdir.group(1)
        env_setup = f'''{indent}if (!androidSdk.isNullOrBlank()) environment("ANDROID_HOME", androidSdk)
{indent}if (!androidNdk.isNullOrBlank()) {{
{indent}    environment("ANDROID_NDK_HOME", androidNdk)
{indent}    environment("NDK_HOME", androidNdk)
{indent}}}
{indent}if (androidNdkBin?.isDirectory == true) {{
{indent}    environment(
{indent}        "PATH",
{indent}        androidNdkBin.absolutePath + File.pathSeparator + System.getenv("PATH").orEmpty()
{indent}    )
{indent}}}
'''
        workdir_at = exec_block.end() + workdir.start()
        source = source[:workdir_at] + env_setup + source[workdir_at:]

    BUILD_TASK.write_text(source, encoding="utf-8", newline="\n")

    # Some Tauri CLI templates omit package declarations from generated Kotlin
    # files. Put RustPlugin.kt in BuildTask's package and import the task
    # explicitly so the files compile consistently across CLI versions.
    if not RUST_PLUGIN.is_file():
        raise SystemExit(f"Generated Rust plugin not found: {RUST_PLUGIN}")
    plugin = RUST_PLUGIN.read_text(encoding="utf-8")
    if not re.search(r"(?m)^package\s+[^\r\n]+\s*$", plugin):
        plugin = BUILD_TASK_PACKAGE + "\n\n" + plugin
        RUST_PLUGIN.write_text(plugin, encoding="utf-8", newline="\n")
    build_task_import = f"import {BUILD_TASK_PACKAGE.removeprefix('package ')}.BuildTask"
    if build_task_import not in plugin:
        package_match = re.search(r"(?m)^package\s+[^\r\n]+\s*$", plugin)
        if not package_match:
            raise SystemExit(f"Could not locate package declaration in {RUST_PLUGIN}")
        plugin = plugin[:package_match.end()] + "\n\n" + build_task_import + plugin[package_match.end():]
        RUST_PLUGIN.write_text(plugin, encoding="utf-8", newline="\n")

    if not BUILD_SRC_GRADLE.is_file():
        raise SystemExit(f"Generated Android buildSrc Gradle file not found: {BUILD_SRC_GRADLE}")
    gradle_build = BUILD_SRC_GRADLE.read_text(encoding="utf-8")
    plugin_class = "com.gmail.solvaus.hybridi.kotlin.RustPlugin"
    implementation_class = re.compile(r'(?m)^(\s*implementationClass\s*=\s*)"[^"]+"\s*$')
    if not implementation_class.search(gradle_build):
        raise SystemExit(f"Could not locate rust plugin implementationClass in {BUILD_SRC_GRADLE}")
    gradle_build = implementation_class.sub(rf'\g<1>"{plugin_class}"', gradle_build, count=1)
    BUILD_SRC_GRADLE.write_text(gradle_build, encoding="utf-8", newline="\n")

    print("Configured generated Rust plugin class, Cargo, and Android NDK environment")


def sync_version() -> None:
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    version_name = config.get("version")
    version_code = config.get("bundle", {}).get("android", {}).get("versionCode")
    if not isinstance(version_name, str) or not version_name:
        raise SystemExit(f"App version is missing from {CONFIG}")
    if isinstance(version_code, bool) or not isinstance(version_code, int) or not 1 <= version_code <= 2_100_000_000:
        raise SystemExit(f"A valid bundle.android.versionCode is required in {CONFIG}")

    lines = PROPERTIES.read_text(encoding="utf-8").splitlines() if PROPERTIES.exists() else []
    lines = [
        line for line in lines
        if not line.startswith(("tauri.android.versionName=", "tauri.android.versionCode="))
    ]
    if not any(line.startswith("// THIS IS AN AUTOGENERATED FILE") for line in lines):
        lines.insert(0, "// THIS IS AN AUTOGENERATED FILE. DO NOT EDIT THIS FILE DIRECTLY.")
    lines.extend((
        f"tauri.android.versionName={version_name}",
        f"tauri.android.versionCode={version_code}",
    ))
    PROPERTIES.parent.mkdir(parents=True, exist_ok=True)
    PROPERTIES.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"Synced Android versionName={version_name}, versionCode={version_code}")


def configure_gullicube(gradle: str) -> str:
    assignment = re.compile(r'\buseLegacyPackaging\s*=\s*(true|false)\b')
    if len(re.findall(r'\buseLegacyPackaging\s*=', gradle)) != len(assignment.findall(gradle)):
        raise SystemExit(f"Unrecognized native library packaging setting in {APP_GRADLE}")
    if assignment.search(gradle):
        gradle = assignment.sub("useLegacyPackaging = true", gradle)
    else:
        android_block = re.compile(r'(?m)^android\s*\{')
        gradle, replaced = android_block.subn(
            'android {\n    packaging { jniLibs { useLegacyPackaging = true } }',
            gradle,
            count=1,
        )
        if replaced != 1:
            raise SystemExit(f"Could not find the Android block in {APP_GRADLE}")

    marker = "// Check the actual bundle produced by Android Studio or the Tauri CLI."
    if "import java.util.zip.ZipFile" not in gradle:
        gradle = "import java.util.zip.ZipFile\n" + gradle
    if marker not in gradle:
        gradle = gradle.rstrip() + "\n" + GULLICUBE_BUNDLE_CHECK
    elif GULLICUBE_BUNDLE_CHECK.strip() not in gradle:
        raise SystemExit(f"Unrecognized Gullicube bundle check in {APP_GRADLE}")
    return gradle


def configure_display() -> None:
    if not MANIFEST.is_file():
        raise SystemExit(f"Generated Android manifest not found: {MANIFEST}")
    manifest = MANIFEST.read_text(encoding="utf-8")
    manifest = re.sub(r'(?m)^[ \t]*android:screenOrientation="[^"]+"[ \t]*\r?\n', "", manifest)
    manifest = re.sub(r'(?m)^[ \t]*android:resizeableActivity="false"[ \t]*\r?\n', "", manifest)
    MANIFEST.write_text(manifest, encoding="utf-8", newline="\n")

    if not APP_GRADLE.is_file():
        raise SystemExit(f"Generated Android application Gradle file not found: {APP_GRADLE}")
    gradle = configure_gullicube(APP_GRADLE.read_text(encoding="utf-8"))
    activity_dependency = re.compile(r'androidx\.activity:activity-ktx:[^"\)]+')
    gradle, replaced = activity_dependency.subn("androidx.activity:activity-ktx:1.13.0", gradle)
    if replaced != 1:
        raise SystemExit(f"Could not update the AndroidX Activity dependency in {APP_GRADLE}")
    if 'androidx.core:core-ktx:1.17.0' not in gradle:
        if gradle.count('dependencies {') != 1:
            raise SystemExit(f"Could not find the application dependency block in {APP_GRADLE}")
        gradle = gradle.replace(
            'dependencies {',
            'dependencies {\n    implementation("androidx.core:core-ktx:1.17.0")',
            1,
        )
    APP_GRADLE.write_text(gradle, encoding="utf-8", newline="\n")

    if not ROOT_GRADLE.is_file():
        raise SystemExit(f"Generated Android root Gradle file not found: {ROOT_GRADLE}")
    root_gradle = ROOT_GRADLE.read_text(encoding="utf-8")
    kotlin_plugin = re.compile(r'org\.jetbrains\.kotlin:kotlin-gradle-plugin:[^"\)]+')
    root_gradle, replaced = kotlin_plugin.subn(
        "org.jetbrains.kotlin:kotlin-gradle-plugin:2.0.21", root_gradle
    )
    if replaced != 1:
        raise SystemExit(f"Could not update the Kotlin Gradle plugin in {ROOT_GRADLE}")
    ROOT_GRADLE.write_text(root_gradle, encoding="utf-8", newline="\n")

    MAIN_ACTIVITY.parent.mkdir(parents=True, exist_ok=True)
    MAIN_ACTIVITY.write_text(MAIN_ACTIVITY_SOURCE, encoding="utf-8", newline="\n")


def main() -> int:
    fix_build_task_package()
    sync_version()
    configure_display()
    print("Configured edge-to-edge display and unrestricted Android orientation/resizing")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
