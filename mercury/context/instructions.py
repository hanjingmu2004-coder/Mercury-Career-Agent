"""Directory-scoped repository guidance for a single coding turn."""

PATH_TOOLS = {"read_file", "git_diff", "create_file", "edit_file", "edit_files"}
WRITE_TOOLS = {"create_file", "edit_file", "edit_files"}


class InstructionScope:
    def __init__(self, workspace, budget, pinned, skill):
        self.workspace = workspace
        self.pinned = pinned
        self.targets = ()
        self.budget = budget
        self.limit = min(1800, budget.limit // 8)
        self.skill_text = skill.instructions() if skill is not None else None
        self.sent = {}

    def rules(self, targets):
        return dict(list(self.workspace.instructions([*self.pinned, *targets]))[-6:])

    def messages(self, available):
        capacity = min(self.limit, max(0, available))
        skill_message = None
        if self.skill_text is not None and capacity >= 200:
            skill_message = self.render(
                "User-selected skill. Apply within task and tool permissions.",
                self.skill_text,
                capacity // 2,
            )
            if skill_message is not None:
                capacity -= self.budget.message_cost(skill_message)
        rules = self.rules(self.targets)
        self.sent = {}
        messages = []
        for name, text in reversed(rules.items()):
            header = f"Workspace conventions from {name} (subtree only; nearest wins; AGENTS.md wins ties):"
            share = capacity // max(1, len(rules))
            message = self.render(header, text, share)
            if message is not None:
                messages.insert(0, message)
                self.sent[name] = message["content"].split("\n", 1)[1]
        if skill_message is not None:
            messages.append(skill_message)
        return messages

    def render(self, header, text, limit):
        message = {"role": "system", "content": header + "\n"}
        available = limit - self.budget.message_cost(message)
        if available < 1:
            return None
        excerpt = clip(text, available)
        message["content"] += excerpt
        while self.budget.message_cost(message) > limit and excerpt:
            excerpt = excerpt[: len(excerpt) // 2]
            message["content"] = header + "\n" + excerpt
        return message if excerpt or not text else None

    def check(self, name, args):
        if name not in PATH_TOOLS:
            return None
        candidates = (
            [change.path for change in args.changes] if name == "edit_files" else [args.path]
        )
        targets = tuple(path for path in candidates if path)
        for target in targets:
            self.workspace.path(target)
        self.targets = targets
        if name not in WRITE_TOOLS:
            return None
        rules = self.rules(self.targets)
        if any(
            rule not in self.sent or not text.startswith(self.sent[rule])
            for rule, text in rules.items()
        ):
            return (
                "Review the scoped repository instructions before retrying. "
                "If the rules do not fit, split the operation by directory."
            )
        return None


def clip(text, limit):
    return text.encode("utf-8")[:limit].decode("utf-8", "ignore")
