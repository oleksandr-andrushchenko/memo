"""Review CloudFormation property changes without printing provider values."""

import json
import re


def property_summary(change):
    # Contexts may contain credentials. Show values only for known numeric fields and package keys.
    before = json.loads(change.get("BeforeContext") or "{}")
    after = json.loads(change.get("AfterContext") or "{}")
    old = before.get("Properties", before)
    new = after.get("Properties", after)
    changes = []
    if change.get("BeforeContext") and change.get("AfterContext"):
        for name in sorted(old.keys() | new.keys()):
            if name not in old or name not in new or old[name] != new[name]:
                label = name if re.fullmatch("[A-Za-z][A-Za-z0-9]*", name) else "property"
                if name in ("MemorySize", "Timeout", "RetentionInDays") and all(
                        str(source.get(name, "")).isdigit() for source in (old, new)):
                    label += f" {old[name]} → {new[name]}"
                if name == "Code" and all(isinstance(source.get(name), dict) and re.fullmatch(
                        r"(?:web|api)-function-[a-f0-9]{16}\.zip", source[name].get("S3Key", "")) for source in (old, new)):
                    label += f" {old[name]['S3Key']} → {new[name]['S3Key']}"
                changes.append(label)
        if not changes and before == after:
            return "no visible property difference"
    if not changes:
        for detail in change.get("Details", []):
            target = detail.get("Target", {})
            name = target.get("Name") or target.get("Attribute", "")
            if re.fullmatch("[A-Za-z][A-Za-z0-9]*", name):
                changes.append(name)
    return ", ".join(dict.fromkeys(changes)) or "no property comparison available"


def review(run, stack, change_set, region):
    args = ["cloudformation", "describe-change-set", "--stack-name", stack, "--change-set-name", change_set,
            "--include-property-values", "--max-items", "50", "--output", "json"]
    tokens = set()
    token = None
    print(f"CloudFormation review for {stack} ({region}) — {change_set.split('/')[-2]}")
    print("Sensitive values are hidden. Check the stack console for details before execution")
    while True:
        page = json.loads(run(args + (["--starting-token", token] if token else []), region=region, capture=True))
        if (page["ChangeSetId"] != change_set or page["Status"] != "CREATE_COMPLETE"
                or page["ExecutionStatus"] != "AVAILABLE"):
            raise ValueError("Change set unavailable for review")
        for entry in page["Changes"]:
            change = entry["ResourceChange"]
            replacement = change.get("Replacement", "False")
            risk = {"True": " [REPLACEMENT]", "Conditional": " [POSSIBLE REPLACEMENT]"}.get(replacement, "")
            if change["Action"] == "Remove":
                risk = " [REMOVAL]"
            print(f"  {change['Action']} {change['LogicalResourceId']} ({change['ResourceType']}){risk}")
            if change["Action"] == "Modify":
                print("    " + property_summary(change))
        token = page.get("NextToken")
        if not token:
            break
        if token in tokens:
            raise ValueError("Repeated change set page")
        tokens.add(token)
    try:
        answer = input(f"Execute this change set for {stack}? [y/N] ")
    except EOFError:
        answer = ""
    if answer.strip().lower() not in ("y", "yes"):
        print("Stopped before executing this change set")
        raise ValueError("Change set was not approved")
