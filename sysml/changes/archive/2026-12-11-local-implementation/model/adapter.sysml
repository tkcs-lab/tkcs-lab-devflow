package Adapter {
    doc /* Runtime adapters, the local sandbox boundary and the shared playbooks. */
    part def ClaudeAdapter {
        doc /* Turns Claude Code hook events into guard actions and declares the plugin commands, skills, agents and board MCP server. */
    }
    part def OpenCodeAdapter {
        doc /* Hosts attended inspection and planning and configures the pinned worker runtime and starts attended local implementation. */
    }
    part def LocalGitHub {
        doc /* Trusted feature publication, exact head CI checks and human review requests. */
    }
    part def WorkerSandbox {
        doc /* Administrator-provisioned runner that isolates each local process, its filesystem view and network. */
    }
    part def Playbooks {
        doc /* Markdown procedures, role prompts, checklists and stack guides that agents follow and that call the tld command line. */
    }
    dependency from ClaudeAdapter to Core::Guard;
    dependency from OpenCodeAdapter to Core::LocalWorkers;
    dependency from OpenCodeAdapter to Core::LocalImplementation;
    dependency from Core::LocalImplementation to LocalGitHub;
    dependency from Core::LocalWorkers to WorkerSandbox;
    dependency from Playbooks to Core::Cli;
}
