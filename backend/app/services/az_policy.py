"""Which `az` commands Claude may run on a person's behalf.

Claude gets the Azure CLI signed in as the *person asking*. This policy is the guard-rail between "Claude can read" and
"Claude can change things". It is enforced in a PreToolUse hook, so a command that fails the policy never runs.

Levels (AZ_POLICY):
  read   list / show / query only
  write  read + create / update / add / set-vote / run   (no deletes)
  full   everything in the Azure DevOps groups (incl. delete, `az devops invoke`); Azure DevOps still applies the
         person's own permissions, so Claude can do exactly what that person can, no more.
Always denied: shell operators, --debug/--verbose (leak tokens), other organizations, login/account/rest/extension.
"""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass

POLICIES = ("read", "write", "full")

# Every Azure DevOps command group. What Claude can do inside them is limited only by what the signed-in person's own
# account may do (Azure DevOps enforces that). Denied: anything that touches the sign-in itself or can send the person's
# token elsewhere (login, logout, account, rest, extension, ad, role ...).
ALLOWED_GROUPS = {"boards", "repos", "pipelines", "devops", "artifacts", "test", "wiki"}
DEVOPS_DENIED = {"login", "logout", "configure"}   # `az devops login` stores/replaces credentials

READ_VERBS = {"list", "show", "query", "get", "download", "list-definitions", "show-definition"}
WRITE_VERBS = {"create", "update", "add", "set-vote", "run", "queue"}
DELETE_VERBS = {"delete", "remove", "destroy"}

SHELL_METACHARS = re.compile(r"[;&|`$<>\n\r(){}]")
FORBIDDEN_FLAGS = {"--debug", "--verbose", "--help-all"}  # --debug prints request headers, including access tokens


@dataclass(frozen=True)
class AzContext:
    config_dir: str  # this person's private AZURE_CONFIG_DIR (their own az sign-in)
    org: str  # the selected Azure DevOps organization
    policy: str  # "read" | "write" | "full"


def describe(policy: str) -> str:
    return {
        "read": "read only (list, show, query)",
        "write": "read and change (create, update, add) but never delete",
        "full": "read, change and delete",
    }.get(policy, "read only")


def check_az_command(command: str, org: str, policy: str) -> tuple[bool, str]:
    """Returns (allowed, reason-if-denied). The reason is shown to Claude so it can adapt or tell the user."""
    if SHELL_METACHARS.search(command):
        return False, "Shell operators (; & | > < $ ` ( ) { } and newlines) are not allowed. Run one plain az command."
    try:
        argv = shlex.split(command)
    except ValueError:
        return False, "Could not parse the command."
    if not argv or argv[0] != "az":
        return False, "Only `az` commands are allowed."
    args = argv[1:]
    path: list[str] = []
    for token in args:  # the command path is the leading words before the first option
        if token.startswith("-"):
            break
        path.append(token)
    if not path:
        return False, "Give a full command such as `az boards work-item show --id 1 --org ...`."
    if path[0] not in ALLOWED_GROUPS:
        return False, f"`az {path[0]}` is not allowed. Only az boards, az repos, az pipelines and az devops project are available."
    if path[0] == "devops" and len(path) > 1 and path[1] in DEVOPS_DENIED:
        return False, f"`az devops {path[1]}` changes the sign-in and is not allowed."

    flags = {a.split("=", 1)[0] for a in args if a.startswith("-")}
    if flags & FORBIDDEN_FLAGS:
        return False, "--debug and --verbose are not allowed because they can print credentials."

    verb = path[-1]
    destructive = verb in DELETE_VERBS or "--destroy" in flags
    if destructive:
        if policy != "full":
            return False, f"Deleting is disabled (policy: {describe(policy)}). Tell the user it is not allowed."
    elif verb in WRITE_VERBS:
        if policy == "read":
            return False, f"Changing things is disabled (policy: {describe(policy)}). Tell the user it is not allowed."
    elif verb not in READ_VERBS and policy != "full":
        return False, f"`{' '.join(path)}` is not a recognised read or change command, so it is not allowed."

    # Pin the organization so Claude cannot wander into other organizations.
    wanted = f"https://dev.azure.com/{org}".lower()
    given = None
    for i, a in enumerate(args):
        if a in ("--org", "--organization") and i + 1 < len(args):
            given = args[i + 1]
        elif a.startswith(("--org=", "--organization=")):
            given = a.split("=", 1)[1]
    if given is None:
        return False, f"Add `--org {wanted}` to the command."
    if given.rstrip("/").lower() != wanted:
        return False, f"Only the selected organization is allowed: --org {wanted}"
    return True, ""
