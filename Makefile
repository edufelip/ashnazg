.PHONY: harness-unit rust-quality android-quality framework-fixtures hermes-fixture integration benchmark quality

PYTHON ?= python3

harness-unit:
	$(PYTHON) -m scripts.harness_unit $(if $(HARNESS_JOBS),--jobs "$(HARNESS_JOBS)")

rust-quality:
	cargo fmt --check
	cargo clippy --all-targets -- -D warnings
	cargo test --locked
	cargo build --release --locked

android-quality:
	cd agent-android && ./gradlew test lint assembleDebug

framework-fixtures:
	cd fixtures/reactnative && npm ci
	cd fixtures && ./gradlew :compose:assembleDebug :reactnative:assembleDebug

hermes-fixture:
	cd fixtures/reactnative && npm ci
	cd fixtures && ./gradlew -PashnazgHermesFixture=true :hermes:assembleDebug
	install -D -m 0600 fixtures/hermes/build/outputs/apk/debug/hermes-debug.apk artifacts/fixtures/hermes.apk
	sha256sum artifacts/fixtures/hermes.apk

integration:
	$(PYTHON) scripts/integration.py

benchmark:
	cargo build --release --locked
	ASHNAZG_BIN="$(CURDIR)/target/release/ashnazg" $(PYTHON) scripts/benchmark.py --iterations 10 --output artifacts/benchmark.json

quality: harness-unit rust-quality android-quality framework-fixtures
