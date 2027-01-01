"""Nothing in publish.yml may publish without Lars' approval.

A job that holds `id-token: write` can sign in to a registry. PyPI accepts it
only from the environment `pypi`, the MCP registry accepts it from any job of
this repository. So every such job has to wait in the environment that
release-check looked at, and run only on its answer.
"""

import re
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "publish.yml"


def jobs_that_can_publish(text):
    body = text.partition("\njobs:\n")[2]
    jobs = re.split(r"(?m)^  (?=[\w-]+:\s*$)", body)
    return [j for j in jobs if re.search(r"(?m)^\s+id-token:\s*write", j)]


def test_every_job_that_can_publish_waits_for_the_approval():
    publishing = jobs_that_can_publish(WORKFLOW.read_text(encoding="utf-8"))
    assert publishing
    for job in publishing:
        name = job.split(":", 1)[0]
        assert re.search(r"(?m)^    environment: pypi$", job), f"{name} has no environment"
        assert "needs.check.outputs.publish == 'true'" in job, f"{name} runs without release-check"
