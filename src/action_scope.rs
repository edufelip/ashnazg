//! Owner-issued action policy. No selectors, tool arguments or screen content
//! can issue a grant. Lease freshness and foreground evidence are checked by
//! the dispatch boundary, including after waiting for the transport.
use anyhow::{Result, ensure};
use clap::ValueEnum;
use serde::{Deserialize, Serialize};

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize, ValueEnum)]
#[serde(rename_all = "snake_case")]
pub enum Profile {
    ReadOnly,
    Fixture,
    Attended,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize, ValueEnum)]
#[serde(rename_all = "snake_case")]
pub enum Action {
    Tap,
    LongPress,
    Type,
    Clear,
    // Reads and operations without an app-confined transport are never
    // selectable as additional grants.
    #[value(skip)]
    Ping,
    #[value(skip)]
    Snapshot,
    #[value(skip)]
    Screenshot,
    #[value(skip)]
    Wait,
    #[value(skip)]
    Logs,
    #[value(skip)]
    ScrollTo,
    #[value(skip)]
    Back,
    #[value(skip)]
    DeepLink,
    #[value(skip)]
    Install,
    #[value(skip)]
    Unknown,
}

impl Action {
    pub fn is_write(self) -> bool {
        matches!(
            self,
            Self::Tap
                | Self::LongPress
                | Self::Type
                | Self::Clear
                | Self::ScrollTo
                | Self::Back
                | Self::DeepLink
                | Self::Install
        )
    }

    fn grantable(self, profile: Profile) -> bool {
        match profile {
            Profile::ReadOnly => false,
            Profile::Attended => matches!(self, Self::Tap | Self::LongPress),
            Profile::Fixture => {
                matches!(self, Self::Tap | Self::LongPress | Self::Type | Self::Clear)
            }
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Decision {
    Allow,
    ReadOnly,
    OperationDenied,
    PackageDenied,
    Unsupported,
    LeaseInvalid,
    StaleGeneration,
    ForegroundUnavailable,
}

impl Decision {
    pub fn reason(self) -> &'static str {
        match self {
            Self::Allow => "allowed",
            Self::ReadOnly => "read_only",
            Self::OperationDenied => "operation_denied",
            Self::PackageDenied => "package_denied",
            Self::Unsupported => "unsupported",
            Self::LeaseInvalid => "lease_invalid",
            Self::StaleGeneration => "stale_generation",
            Self::ForegroundUnavailable => "foreground_unavailable",
        }
    }

    pub(crate) fn audit(self, action: Action) {
        tracing::info!(target: "ashnazg::action_scope", operation = ?action, decision = self.reason());
    }
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ActionScope {
    profile: Profile,
    packages: Vec<String>,
    operations: Vec<Action>,
}

impl ActionScope {
    pub fn new(profile: Profile, packages: Vec<String>, operations: Vec<Action>) -> Result<Self> {
        let scope = Self {
            profile,
            packages,
            operations,
        };
        scope.validate()?;
        Ok(scope)
    }

    pub fn validate(&self) -> Result<()> {
        ensure!(
            (1..=32).contains(&self.packages.len()),
            "scope requires 1 to 32 packages"
        );
        ensure!(
            self.profile != Profile::Attended || self.packages.len() == 1,
            "attended scope requires exactly one package"
        );
        for (i, package) in self.packages.iter().enumerate() {
            ensure!(
                package.len() <= 255
                    && package.contains('.')
                    && crate::host::valid_package_name(package),
                "invalid scope package"
            );
            ensure!(
                !self.packages[..i].contains(package),
                "duplicate scope package"
            );
        }
        for (i, action) in self.operations.iter().enumerate() {
            ensure!(
                action.grantable(self.profile),
                "operation unavailable in this scope"
            );
            ensure!(
                !self.operations[..i].contains(action),
                "duplicate scope operation"
            );
        }
        Ok(())
    }

    pub fn profile(&self) -> Profile {
        self.profile
    }

    pub fn permits_package(&self, package: &str) -> bool {
        self.packages.iter().any(|allowed| allowed == package)
    }

    /// The live explorer is intentionally narrower than a general fixture
    /// lease. It may inspect one fresh fixture and issue only explicit taps.
    pub(crate) fn is_exact_fixture_tap(&self, package: &str) -> bool {
        self.profile == Profile::Fixture
            && self.packages.len() == 1
            && self.packages[0] == package
            && self.operations.len() == 1
            && self.operations[0] == Action::Tap
    }

    /// Reject ungranted operations before contacting even the read-only probe.
    pub(crate) fn preflight(&self, action: Action) -> Decision {
        match action {
            Action::Ping | Action::Snapshot => Decision::Allow,
            _ if self.profile == Profile::ReadOnly && action.is_write() => Decision::ReadOnly,
            _ if !action.grantable(self.profile) => Decision::Unsupported,
            _ if !self.operations.contains(&action) => Decision::OperationDenied,
            _ => Decision::Allow,
        }
    }

    /// Decide for the exact package observed by the acting agent.
    pub fn decide(&self, action: Action, package: &str) -> Decision {
        match self.preflight(action) {
            Decision::Allow if !self.permits_package(package) => Decision::PackageDenied,
            decision => decision,
        }
    }
}
