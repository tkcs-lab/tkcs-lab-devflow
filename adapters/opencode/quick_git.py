"""Git and GitHub operations of the trusted quick controller. No worker credentials."""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess

from tld.guard import trust
from tld.guard.action import Action

REPO_URL = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)\.git", re.ASCII)


class Blocked(ValueError):
    pass


def output(argv, *, cwd, env=None, data=None, timeout=30):
    result = subprocess.run(argv, cwd=cwd, env=env, input=data, capture_output=True, timeout=timeout)
    if result.returncode:
        # Remote/tool output is data. Record the operation at the call site.
        raise Blocked(f"{argv[0]} exited {result.returncode}")
    return result.stdout


class Remote:
    def __init__(self, project, scope):
        self.project = project
        self.scope = scope
        self.url = trust.origin_url(str(project))
        match = REPO_URL.fullmatch(self.url or "")
        if not match:
            raise Blocked("quick requires a canonical GitHub HTTPS origin")
        self.repo = match[1]
        self.env = {**os.environ, "GH_HOST": "github.com", "GH_PROMPT_DISABLED": "1",
                    "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_NO_REPLACE_OBJECTS": "1"}
        self.env = {k: v for k, v in self.env.items() if not k.startswith("GIT_CONFIG_")
                    or k in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM")}
        for key in (*trust.STRIP_ENV, "GH_DEBUG", "GIT_TRACE", "GIT_CURL_VERBOSE"):
            self.env.pop(key, None)

    def gh(self, *args):
        return json.loads(output(["gh", "api", "--hostname", "github.com", *args],
                                 cwd=self.project, env=self.env))

    def api(self, suffix="", *args):
        return self.gh(f"repos/{self.repo}{suffix}", *args)

    def identity(self):
        login = self.gh("user")["login"]
        permissions = self.api()["permissions"]
        if (login != self.scope.profile["git"].get("bot_login") or not permissions.get("push")
                or permissions.get("maintain") or permissions.get("admin")):
            raise Blocked("quick needs the trusted profile's scoped write identity")
        return login

    def tracking(self, issue, title, request, login, run):
        if issue is not None:
            data = self.api(f"/issues/{issue}")
            author = (data.get("user") or {}).get("login")
            if ("pull_request" in data or data.get("state") != "open" or not author or author == login
                    or data["user"].get("type") != "User"
                    or self.api(f"/collaborators/{author}/permission")["permission"]
                    not in ("write", "maintain", "admin")):
                raise Blocked("the tracking issue needs an open issue from a trusted human collaborator")
            return issue
        self.guard("gh", "issue", "create", "--repo", self.repo, "--title", title, "--body", request)
        data = self.api("/issues", "-f", f"title={title}", "-f", f"body=## Request\n\n{request}\n\nQuick run {run}")
        return self.number(data)

    def branch_available(self):
        result = output(self.git_argv("ls-remote", "--heads", self.url, f"refs/heads/{self.scope.branch}"),
                        cwd=self.project, env=self.env)
        if result:
            raise Blocked("the run's feature branch already exists")

    def git_argv(self, *args):
        return ["git", *trust.SAFE_OPTS, "-c", "credential.helper=", "-c",
                "credential.helper=!gh auth git-credential", *args]

    def guard(self, *args):
        action = Action("shell", self.scope.project, self.scope.project, command=shlex.join(args))
        decision = self.scope.pre_action(action)
        if decision.verdict != "allow":
            raise Blocked(decision.reason)

    def publish(self, stage, head, title, body):
        refspec = f"{head}:refs/heads/{self.scope.branch}"
        self.branch_available()
        if trust.remote_default(str(self.project), self.url) != (self.scope.main, self.scope.base):
            raise Blocked("the remote default branch moved; start a fresh reviewed run")
        self.guard("git", "push", self.url, refspec)
        self.guard("gh", "pr", "create", "--repo", self.repo, "--base", self.scope.main, "--head", self.scope.branch)
        output(self.git_argv("push", self.url, refspec), cwd=stage, env=self.env, timeout=60)
        return self.api("/pulls", "-f", f"title={title}", "-f", f"body={body}",
                        "-f", f"base={self.scope.main}", "-f", f"head={self.scope.branch}")

    def request_review(self, number, owners):
        if owners:
            self.guard("gh", "pr", "edit", str(number), "--add-reviewer", ",".join(owners))
            self.api(f"/pulls/{number}/requested_reviewers", *(arg for owner in owners
                      for arg in ("-f", f"reviewers[]={owner}")))

    def checks(self, number, head):
        data = self.api(f"/pulls/{number}")
        if data.get("state") != "open" or data["head"]["sha"] != head:
            raise Blocked("the pull request closed or its head changed")
        checks = self.api(f"/commits/{head}/check-runs?per_page=100")
        if checks["total_count"] > len(checks["check_runs"]):
            raise Blocked("check-run pagination is required")
        statuses = self.api(f"/commits/{head}/status?per_page=100")
        if statuses["total_count"] > len(statuses["statuses"]):
            raise Blocked("commit-status pagination is required")
        return {"checks": [{k: row[k] for k in ("name", "status", "conclusion")} for row in checks["check_runs"]],
                "statuses": [{k: row[k] for k in ("context", "state")} for row in statuses["statuses"]]}

    @staticmethod
    def number(data):
        value = data.get("number")
        if type(value) is not int or value < 1:
            raise Blocked("GitHub did not return an issue or pull request number")
        return value
