package Delivery {
    doc /* How the toolkit is shipped. */
    part def BoardDeploy {
        doc /* Container deployment of the board server, bound to the local host. */
    }
    part def VerificationRunner {
        doc /* Runner client, host launcher and throwaway verifier containers that provide the sandbox for verification commands. */
    }
    dependency from BoardDeploy to Board::BoardServer;
    dependency from VerificationRunner to Adapter::WorkerSandbox;
}
