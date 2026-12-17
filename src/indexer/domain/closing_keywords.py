"""The closing keywords of GitHub in the body of a pull request, such as `Closes #28`.

See https://docs.github.com/en/issues/tracking-your-work-with-issues/using-issues/linking-a-pull-request-to-an-issue
"""

import re

# HTML comments and code are not read: a template often has `<!-- Fixes #123 -->`.
HIDDEN = re.compile(r"<!--.*?(-->|\Z)|^[ \t]*(```|~~~).*?(^[ \t]*\2|\Z)|`[^`\n]*`", re.S | re.M)

# A keyword, then spaces or a colon, then `#n` or `owner/name#n`. Each issue needs a keyword.
CLOSING = re.compile(
    r"(?<![\w-])(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?)(?:[ \t]*:[ \t]*|[ \t]+)"
    r"([\w.-]+/[\w.-]+)?#(\d+)(?!\w)",
    re.I,
)


def closing_references(body: str | None, repository: str) -> tuple[tuple[str, int], ...]:
    """Give the issues that the body says it closes, as (`owner/name` in lower case, number).

    `repository` is the one of the pull request: `#n` means an issue of it.
    """
    text = HIDDEN.sub(" ", body or "")
    found = (
        ((other or repository).lower(), int(number)) for other, number in CLOSING.findall(text)
    )
    return tuple(dict.fromkeys(found))
