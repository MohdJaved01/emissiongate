"""Accepting by comment, where the platform has no labels that say who added them (ADR-0073).

Azure DevOps and Bitbucket cannot be asked, with a token that a pipeline should have, whether
somebody else may push. So the policy names who may accept, by the platform's ID of the account: a
display name can be changed by its owner. The comment has everything that a label and a review have
elsewhere: `eg/carbon-accepted COMMIT Needed for the launch`.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from emissiongate.tools.scm import MARKER, Fits, ScmError
from emissiongate.tools.scm.rest import PAUSE_S, Rest, Unsure, understood

log = logging.getLogger(__name__)
ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)


@dataclass(frozen=True)
class Comment:
    place: str  # its path in the API
    author: str  # the ID of the account
    text: str
    changed: bool  # after it was written


def account(value: object) -> str:
    """An account's ID, without the braces that Bitbucket puts around it."""
    if not isinstance(value, str) or not ID.fullmatch(value.strip("{}")):
        raise TypeError
    return value.strip("{}").lower()


def accepted(
    comments: Sequence[Comment], label: str, head_sha: str, fits: Fits | None = None
) -> tuple[str | None, str | None]:
    """(who, why) of the last comment that accepts `head_sha`: of one that is enough if there is
    one, so that nobody can get in the way of somebody who may.

    The commit has to be there in full. One that begins with the same 8 characters as another is
    made within minutes, and would inherit its acceptance."""
    form = re.compile(
        rf"\s*`?{re.escape(label)}`?\s+`?{re.escape(head_sha)}`?(?=[\s:,])[\s:,-]*(\S.*)",
        re.S,
    )
    found = [
        (c.author, m[1].strip())
        for c in comments
        if not c.changed and (m := form.fullmatch(c.text))
    ]
    best = [f for f in found if fits and fits(*f)] or found
    return best[-1] if best else (None, None)


class ByComment(Rest):
    """What Azure DevOps and Bitbucket have in common. An adapter says how comments are read,
    written and removed."""

    marker = MARKER  # what our comment starts with

    def _comments(self, pr: int) -> list[Comment]:
        """Those of people and of ours, the oldest first."""
        raise NotImplementedError

    def _write(self, pr: int, body: str) -> tuple[Comment, str]:
        """A new comment, and its address."""
        raise NotImplementedError

    def _shown(self, body: str) -> str:
        return body

    @understood
    def acceptance(
        self, pr: int, label: str, head_sha: str, fits: Fits | None = None
    ) -> tuple[str | None, str | None]:
        return accepted(self._comments(pr), label, head_sha, fits)

    def member(self, team: str, login: str) -> bool:
        return False  # never asked: only people whom the policy names count

    @understood
    def upsert_comment(self, pr: int, body: str) -> str:
        """Write the gate's comment, then remove its earlier ones. The answer says which account
        we are, and only that one's are removed: a job's token cannot always ask for it."""
        if not body.startswith(MARKER):
            raise ScmError("gate comment must start with the sticky marker")
        shown = self._shown(body)
        try:
            ours, url = self._write(pr, shown)
        except Unsure:  # if it was written after all, it is removed below
            self._wait(PAUSE_S, "the comment", None, "unavailable")
            ours, url = self._write(pr, shown)
        try:
            for c in self._comments(pr):
                old = c.author == ours.author and c.text.startswith(self.marker)
                if old and c.place != ours.place:
                    self._request("DELETE", c.place, **self._more())
        except ScmError as exc:  # the new one is there, which is what counts
            log.warning("an earlier comment could not be removed", extra={"code": exc.code})
        return url

    def _more(self) -> dict[str, Any]:
        """What every request has beside its path."""
        return {}
