//! Offline inspection and compatibility diagnostics for Android APKs.

use anyhow::{Result, anyhow};
use serde::Serialize;
use std::{
    path::Path,
    time::{Duration, Instant},
};
use tokio_util::sync::CancellationToken;

pub(crate) const INSPECTION_LIMIT_BYTES: u64 = 512 * 1024 * 1024;
pub const NATIVE_LIMIT_BYTES: u64 = 128 * 1024 * 1024;

#[derive(Clone, Debug, Serialize)]
pub struct NativeLibReport {
    pub path: String,
    pub abi: String,
    pub bytes: u64,
    pub compressed_bytes: u64,
}

#[derive(Clone, Debug, Serialize)]
pub struct ApkDoctorReport {
    pub schema_version: u8,
    pub execution: &'static str,
    pub sha256: String,
    pub bytes: u64,
    pub package: String,
    pub version_name: Option<String>,
    pub version_code: Option<u64>,
    pub min_sdk: Option<u32>,
    pub target_sdk: Option<u32>,
    pub launchers: Vec<String>,
    pub abis: Vec<String>,
    pub native_libs: Vec<NativeLibReport>,
    pub native_limit_bytes: u64,
    pub within_native_limit: bool,
    pub debuggable: Option<bool>,
    pub required_features: Vec<String>,
    pub warnings: Vec<String>,
}

/// Diagnoses one local APK without installing, launching, contacting a
/// repository, reading `ANDROID_SERIAL`, or invoking any external tool.
pub fn diagnose(path: &Path) -> Result<ApkDoctorReport> {
    let file = crate::apk_manifest::open_regular_nofollow(path)
        .map_err(|_| anyhow!("APK doctor could not read APK"))?;
    let cancel = CancellationToken::new();
    let inspected = crate::apk_manifest::inspect_bounded_apk(
        &file,
        INSPECTION_LIMIT_BYTES,
        Instant::now() + Duration::from_secs(30),
        &cancel,
    )
    .map_err(|_| anyhow!("APK doctor could not read APK"))?;
    let manifest = crate::axml_package::manifest_info(
        &inspected.manifest,
        Instant::now() + Duration::from_secs(10),
        &cancel,
    )
    .map_err(|_| anyhow!("APK doctor could not read APK"))?;
    let mut native_libs = Vec::new();
    let mut abis = std::collections::BTreeSet::new();
    for member in &inspected.members {
        let Some(rest) = member.path.strip_prefix("lib/") else {
            continue;
        };
        let mut parts = rest.split('/');
        let Some(abi) = parts.next() else { continue };
        let Some(name) = parts.next() else { continue };
        if parts.next().is_some() || !name.ends_with(".so") {
            continue;
        }
        if member.uncompressed_size == 0 {
            return Err(anyhow!("APK doctor could not read APK"));
        }
        abis.insert(abi.to_owned());
        native_libs.push(NativeLibReport {
            path: member.path.clone(),
            abi: abi.to_owned(),
            bytes: member.uncompressed_size,
            compressed_bytes: member.compressed_size,
        });
    }
    native_libs.sort_by(|left, right| left.path.cmp(&right.path));
    let mut warnings = Vec::new();
    let within_native_limit = inspected.bytes <= NATIVE_LIMIT_BYTES;
    if !within_native_limit {
        warnings.push(format!(
            "APK is larger than the legacy native install limit of {NATIVE_LIMIT_BYTES} bytes"
        ));
    }
    let details = ManifestDetails::from_info(&manifest);
    warnings.extend(details.warnings);
    Ok(ApkDoctorReport {
        schema_version: 1,
        execution: "offline",
        sha256: inspected.sha256,
        bytes: inspected.bytes,
        package: manifest.package,
        version_name: details.version_name,
        version_code: details.version_code,
        min_sdk: details.min_sdk,
        target_sdk: details.target_sdk,
        launchers: details.launchers,
        abis: abis.into_iter().collect(),
        native_libs,
        native_limit_bytes: NATIVE_LIMIT_BYTES,
        within_native_limit,
        debuggable: details.debuggable,
        required_features: details.required_features,
        warnings,
    })
}

#[derive(Default)]
struct ManifestDetails {
    version_name: Option<String>,
    version_code: Option<u64>,
    min_sdk: Option<u32>,
    target_sdk: Option<u32>,
    launchers: Vec<String>,
    debuggable: Option<bool>,
    required_features: Vec<String>,
    warnings: Vec<String>,
}

impl ManifestDetails {
    fn from_info(info: &crate::axml_package::ManifestInfo) -> Self {
        let mut details = Self::default();
        let manifest = info.elements.iter().find(|item| item.name == "manifest");
        if let Some(element) = manifest {
            details.version_name = string_attr(element, "versionName");
            details.version_code = integer_attr(element, "versionCode");
        }
        for element in &info.elements {
            match element.name.as_str() {
                "uses-sdk" => {
                    details.min_sdk = integer_attr(element, "minSdkVersion")
                        .and_then(|value| u32::try_from(value).ok());
                    details.target_sdk = integer_attr(element, "targetSdkVersion")
                        .and_then(|value| u32::try_from(value).ok());
                }
                "application" => {
                    details.debuggable = bool_attr(element, "debuggable");
                }
                "uses-feature" => {
                    let required = bool_attr(element, "required").unwrap_or(true);
                    if required {
                        if let Some(name) = string_attr(element, "name") {
                            details.required_features.push(name);
                        } else {
                            details.warnings.push(
                                "required feature name uses an unresolved resource reference"
                                    .into(),
                            );
                        }
                    }
                }
                _ => {}
            }
        }
        details.launchers = launcher_names(info);
        details.required_features.sort();
        details.required_features.dedup();
        details.launchers.sort();
        details.launchers.dedup();
        details
    }
}

fn string_attr(element: &crate::axml_package::ManifestElement, name: &str) -> Option<String> {
    element
        .attributes
        .iter()
        .find(|attribute| attribute.name == name)
        .and_then(|attribute| match &attribute.value {
            crate::axml_package::ManifestValue::String(value) => Some(value.clone()),
            crate::axml_package::ManifestValue::Typed { .. } => attribute.raw.clone(),
        })
}

fn integer_attr(element: &crate::axml_package::ManifestElement, name: &str) -> Option<u64> {
    element
        .attributes
        .iter()
        .find(|attribute| attribute.name == name)
        .and_then(|attribute| match attribute.value {
            crate::axml_package::ManifestValue::Typed {
                kind: 16 | 17,
                value,
            } => Some(u64::from(value)),
            crate::axml_package::ManifestValue::String(ref value) => value.parse().ok(),
            _ => None,
        })
}

fn bool_attr(element: &crate::axml_package::ManifestElement, name: &str) -> Option<bool> {
    element
        .attributes
        .iter()
        .find(|attribute| attribute.name == name)
        .and_then(|attribute| match attribute.value {
            crate::axml_package::ManifestValue::Typed { kind: 18, value } => Some(value != 0),
            crate::axml_package::ManifestValue::String(ref value) => match value.as_str() {
                "true" | "1" => Some(true),
                "false" | "0" => Some(false),
                _ => None,
            },
            _ => None,
        })
}

fn launcher_names(info: &crate::axml_package::ManifestInfo) -> Vec<String> {
    let mut launchers = Vec::new();
    for (filter_index, filter) in info.elements.iter().enumerate() {
        if filter.name != "intent-filter"
            || !filter
                .ancestors
                .iter()
                .any(|name| name == "activity" || name == "activity-alias")
        {
            continue;
        }
        let has_main = info
            .elements
            .iter()
            .skip(filter_index + 1)
            .take_while(|item| {
                item.ancestors.len() > filter.ancestors.len()
                    && item.ancestors[..filter.ancestors.len()] == filter.ancestors[..]
            })
            .any(|item| {
                item.name == "action"
                    && string_attr(item, "name").as_deref() == Some("android.intent.action.MAIN")
            });
        let has_launcher = info
            .elements
            .iter()
            .skip(filter_index + 1)
            .take_while(|item| {
                item.ancestors.len() > filter.ancestors.len()
                    && item.ancestors[..filter.ancestors.len()] == filter.ancestors[..]
            })
            .any(|item| {
                item.name == "category"
                    && string_attr(item, "name").as_deref()
                        == Some("android.intent.category.LAUNCHER")
            });
        if !(has_main && has_launcher) {
            continue;
        }
        let Some(activity_position) = filter
            .ancestors
            .iter()
            .rposition(|name| name == "activity" || name == "activity-alias")
        else {
            continue;
        };
        let activity_name = filter.ancestors.get(activity_position).and_then(|_| {
            info.elements[..filter_index]
                .iter()
                .rev()
                .find(|item| {
                    item.name == filter.ancestors[activity_position]
                        && item.ancestors.as_slice() == &filter.ancestors[..activity_position]
                })
                .and_then(|item| string_attr(item, "name"))
        });
        if let Some(name) = activity_name {
            launchers.push(name);
        }
    }
    launchers
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use std::{
        fs::OpenOptions,
        io::{Seek, SeekFrom, Write},
        path::Path,
    };
    use tempfile::tempdir;

    fn zip(entries: &[(&str, &[u8])]) -> Vec<u8> {
        let mut bytes = Vec::new();
        let mut central = Vec::new();
        for (name, payload) in entries {
            let offset = bytes.len() as u32;
            bytes.extend_from_slice(&0x04034b50u32.to_le_bytes());
            bytes.extend_from_slice(&20u16.to_le_bytes());
            bytes.extend_from_slice(&0u16.to_le_bytes());
            bytes.extend_from_slice(&0u16.to_le_bytes());
            bytes.extend_from_slice(&0u32.to_le_bytes());
            bytes.extend_from_slice(&rawzip::crc32(payload).to_le_bytes());
            bytes.extend_from_slice(&(payload.len() as u32).to_le_bytes());
            bytes.extend_from_slice(&(payload.len() as u32).to_le_bytes());
            bytes.extend_from_slice(&(name.len() as u16).to_le_bytes());
            bytes.extend_from_slice(&0u16.to_le_bytes());
            bytes.extend_from_slice(name.as_bytes());
            bytes.extend_from_slice(payload);

            central.extend_from_slice(&0x02014b50u32.to_le_bytes());
            central.extend_from_slice(&20u16.to_le_bytes());
            central.extend_from_slice(&20u16.to_le_bytes());
            central.extend_from_slice(&0u16.to_le_bytes());
            central.extend_from_slice(&0u16.to_le_bytes());
            central.extend_from_slice(&0u32.to_le_bytes());
            central.extend_from_slice(&rawzip::crc32(payload).to_le_bytes());
            central.extend_from_slice(&(payload.len() as u32).to_le_bytes());
            central.extend_from_slice(&(payload.len() as u32).to_le_bytes());
            central.extend_from_slice(&(name.len() as u16).to_le_bytes());
            central.extend_from_slice(&0u16.to_le_bytes());
            central.extend_from_slice(&0u16.to_le_bytes());
            central.extend_from_slice(&0u16.to_le_bytes());
            central.extend_from_slice(&0u16.to_le_bytes());
            central.extend_from_slice(&0u32.to_le_bytes());
            central.extend_from_slice(&offset.to_le_bytes());
            central.extend_from_slice(name.as_bytes());
        }
        let central_offset = bytes.len() as u32;
        bytes.extend_from_slice(&central);
        bytes.extend_from_slice(&0x06054b50u32.to_le_bytes());
        bytes.extend_from_slice(&0u16.to_le_bytes());
        bytes.extend_from_slice(&0u16.to_le_bytes());
        bytes.extend_from_slice(&(entries.len() as u16).to_le_bytes());
        bytes.extend_from_slice(&(entries.len() as u16).to_le_bytes());
        bytes.extend_from_slice(&(central.len() as u32).to_le_bytes());
        bytes.extend_from_slice(&central_offset.to_le_bytes());
        bytes.extend_from_slice(&0u16.to_le_bytes());
        bytes
    }

    pub(crate) fn valid_apk() -> Vec<u8> {
        let manifest = include_bytes!("../rust-tests/fixtures/apk-manifests/native.axml");
        zip(&[
            ("AndroidManifest.xml", manifest),
            ("lib/arm64-v8a/libmain.so", b"arm64"),
            ("lib/x86_64/libmain.so", b"x86_64"),
        ])
    }

    #[test]
    fn malformed_input_is_reported_without_a_runtime_tool() {
        let error = diagnose(Path::new("not-an-apk")).unwrap_err();
        assert_eq!(error.to_string(), "APK doctor could not read APK");
    }

    #[test]
    fn doctor_reports_manifest_package_abis_and_digest_offline() {
        let directory = tempdir().unwrap();
        let path = directory.path().join("fixture.apk");
        let bytes = valid_apk();
        std::fs::write(&path, &bytes).unwrap();
        let report = diagnose(&path).unwrap();
        assert_eq!(report.execution, "offline");
        assert_eq!(report.package, "dev.ashnazg.fixture");
        assert_eq!(report.abis, ["arm64-v8a", "x86_64"]);
        assert_eq!(report.bytes, bytes.len() as u64);
        assert_eq!(report.sha256.len(), 64);
        assert!(report.within_native_limit);
        let json = serde_json::to_value(&report).unwrap();
        assert_eq!(json["execution"], "offline");
        assert_eq!(json["within_native_limit"], true);
    }

    #[test]
    fn doctor_refuses_a_symlink_without_touching_the_target() {
        let directory = tempdir().unwrap();
        let target = directory.path().join("target.apk");
        let link = directory.path().join("link.apk");
        std::fs::write(&target, valid_apk()).unwrap();
        std::os::unix::fs::symlink(&target, &link).unwrap();
        assert_eq!(
            diagnose(&link).unwrap_err().to_string(),
            "APK doctor could not read APK"
        );
        assert!(target.exists());
    }

    #[test]
    fn doctor_diagnoses_a_valid_apk_over_the_legacy_native_limit() {
        let directory = tempdir().unwrap();
        let path = directory.path().join("large.apk");
        let manifest = include_bytes!("../rust-tests/fixtures/apk-manifests/native.axml");
        let prefix = zip(&[("AndroidManifest.xml", manifest)]);
        let eocd = prefix.len() - 22;
        let central_offset = u32::from_le_bytes(prefix[eocd + 16..eocd + 20].try_into().unwrap());
        let central_size = u32::from_le_bytes(prefix[eocd + 12..eocd + 16].try_into().unwrap());
        let mut file = OpenOptions::new()
            .create_new(true)
            .write(true)
            .read(true)
            .open(&path)
            .unwrap();
        file.write_all(&prefix[..central_offset as usize]).unwrap();
        let padding = NATIVE_LIMIT_BYTES + 1;
        let padding_offset = central_offset + (padding as u32) + 30 + 11;
        let mut local = Vec::new();
        local.extend_from_slice(&0x04034b50u32.to_le_bytes());
        local.extend_from_slice(&20u16.to_le_bytes());
        local.extend_from_slice(&0u16.to_le_bytes());
        local.extend_from_slice(&0u16.to_le_bytes());
        local.extend_from_slice(&0u32.to_le_bytes());
        local.extend_from_slice(&0u32.to_le_bytes());
        local.extend_from_slice(&(padding as u32).to_le_bytes());
        local.extend_from_slice(&(padding as u32).to_le_bytes());
        local.extend_from_slice(&11u16.to_le_bytes());
        local.extend_from_slice(&0u16.to_le_bytes());
        local.extend_from_slice(b"padding.bin");
        file.write_all(&local).unwrap();
        file.set_len(u64::from(padding_offset)).unwrap();
        file.seek(SeekFrom::Start(u64::from(padding_offset)))
            .unwrap();
        let mut central_padding = Vec::new();
        central_padding.extend_from_slice(&0x02014b50u32.to_le_bytes());
        central_padding.extend_from_slice(&20u16.to_le_bytes());
        central_padding.extend_from_slice(&20u16.to_le_bytes());
        central_padding.extend_from_slice(&0u16.to_le_bytes());
        central_padding.extend_from_slice(&0u16.to_le_bytes());
        central_padding.extend_from_slice(&0u32.to_le_bytes());
        central_padding.extend_from_slice(&0u32.to_le_bytes());
        central_padding.extend_from_slice(&(padding as u32).to_le_bytes());
        central_padding.extend_from_slice(&(padding as u32).to_le_bytes());
        central_padding.extend_from_slice(&11u16.to_le_bytes());
        central_padding.extend_from_slice(&0u16.to_le_bytes());
        central_padding.extend_from_slice(&0u16.to_le_bytes());
        central_padding.extend_from_slice(&0u16.to_le_bytes());
        central_padding.extend_from_slice(&0u16.to_le_bytes());
        central_padding.extend_from_slice(&0u32.to_le_bytes());
        central_padding.extend_from_slice(&central_offset.to_le_bytes());
        central_padding.extend_from_slice(b"padding.bin");
        let central_start = padding_offset;
        file.write_all(&prefix[central_offset as usize..eocd])
            .unwrap();
        file.write_all(&central_padding).unwrap();
        file.write_all(&prefix[eocd..eocd + 22]).unwrap();
        let end = file.stream_position().unwrap();
        file.seek(SeekFrom::Start(end - 22 + 8)).unwrap();
        file.write_all(&2u16.to_le_bytes()).unwrap();
        file.write_all(&2u16.to_le_bytes()).unwrap();
        file.write_all(&(central_size + central_padding.len() as u32).to_le_bytes())
            .unwrap();
        file.write_all(&central_start.to_le_bytes()).unwrap();
        file.flush().unwrap();
        drop(file);
        let report = diagnose(&path).unwrap();
        assert_eq!(report.package, "dev.ashnazg.fixture");
        assert_eq!(
            report.bytes,
            padding_offset as u64 + central_size as u64 + central_padding.len() as u64 + 22
        );
        assert!(!report.within_native_limit);
        assert_eq!(report.native_limit_bytes, NATIVE_LIMIT_BYTES);
    }
}
