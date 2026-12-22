package Core {
    doc /* The tld library: the command line and the rules, plans and operations behind it. */
    port def CommandSurface {
        doc /* The tld command groups other components call. */
    }
    part def Cli {
        doc /* Dispatches each tld group and command to the module that runs it. */
        port commands : CommandSurface;
    }
    part def Profile {
        doc /* Resolves the project profile (the repository's keys, the pinned org base and the built-in defaults), validates the result against its schema and patches it. */
    }
    part def ProfileBase {
        doc /* Fetches the pinned org base profile by commit, caches it under the git directory and refuses a base that holds anything but allowed keys or token-like text. */
    }
    part def Plan {
        doc /* Validates plan manifests and tracks phase status, scope drift and active runs. */
    }
    part def Roles {
        doc /* Decides which review roles a point requires and verifies their reports. */
    }
    part def LocalWorkers {
        doc /* Supervises local workers, builds controlled Git snapshots, stages checked proposals and records verification evidence. */
    }
    part def LocalImplementation {
        doc /* Schedules approved phases, records execution, integrates checked proposals and gates publication. */
    }
    part def Guard {
        doc /* Tool-agnostic guard rules and the definition-of-done gate; each rule maps an action to a decision. */
    }
    part def Ops {
        doc /* Repository operations behind the ops commands, such as docs index, release preparation, specs and the architecture model. */
    }
    part def SysmlLib {
        doc /* Parses, checks, lays out and draws the architecture model. */
    }
    part def OpenCodeAssets {
        doc /* Builds the namespaced OpenCode skills, agents and commands from the shipped playbooks, roles and adapter assets, and applies, checks and removes them in an administrator-owned configuration tree with a manifest, collision checks, an exclusive lock and a recoverable journal. */
    }
    part def CodexAssets {
        doc /* Registers and verifies a versioned Cloud planning skill backed by the packaged procedures. */
    }
    dependency from Cli to CodexAssets;
    dependency from CodexAssets to Adapter::Playbooks;
    dependency from Cli to Profile;
    dependency from Cli to Plan;
    dependency from Cli to Roles;
    dependency from Cli to Guard;
    dependency from Cli to Ops;
    dependency from Cli to Board::BoardClient;
    dependency from Cli to OpenCodeAssets;
    dependency from OpenCodeAssets to Adapter::Playbooks;
    dependency from Guard to Board::BoardClient;
    dependency from Plan to Guard;
    dependency from LocalImplementation to LocalWorkers;
    dependency from LocalImplementation to Plan;
    dependency from LocalImplementation to Ops;
    dependency from LocalWorkers to Guard;
    dependency from LocalWorkers to Plan;
    dependency from LocalWorkers to Roles;
    dependency from Roles to Plan;
    dependency from Roles to Profile;
    dependency from Profile to Plan;
    dependency from Profile to ProfileBase;
    dependency from Profile to Guard;
    dependency from ProfileBase to Guard;
    dependency from Guard to Profile;
    dependency from Plan to Profile;
    dependency from Ops to Profile;
    dependency from Ops to SysmlLib;
}
