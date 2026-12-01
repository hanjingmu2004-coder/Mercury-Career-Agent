"""Known JavaScript entry points for project-local verification tools."""

NODE_RUNNERS = {
    "vitest": "node_modules/vitest/vitest.mjs",
    "tsc": "node_modules/typescript/bin/tsc",
    "jest": "node_modules/jest/bin/jest.js",
}


def node_runner_name(entry):
    path = entry.replace("\\", "/").removeprefix("./")
    if ".." in path.split("/"):
        return None
    for name, expected in NODE_RUNNERS.items():
        if path == expected or path.endswith("/" + expected):
            return name
    return None
