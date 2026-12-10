# JIRA_Checker

A tool for validating JIRA tickets

---

## Features

1. Deployment Note Validation
    - Extracts and validates remote links from JIRA issues
    - Fetches and checks Confluence page content
    - Ensures release notes are present and correctly linked

2. Linked Dependency Validation
    - Checks for proper linking between dependent tickets
    - Validates sprint assignments for linked issues
    - Supports whitelisting with `SuppressScanning` label
    - Provides detailed warnings for dependency issues

3. GitHub Development Validation
    - Checks Done and Accepted tickets and their heading clones for open PRs
    - Only if no open PR is found, checks for branches with no linked PR of any status, starting at the oldest heading clone and working back to the current ticket. Stops at the first ticket with a confirmed unpaired branch.
    - Flags those branches only if their exact names still exist on GitHub; deleted or renamed branches are skipped
    - Reopens the current ticket and posts one comment with the open PRs or, if there are none, the confirmed unpaired branches

## Requirements

- Python 3.8+
- `requests` library

## Installation

```bash
pip install -r requirements.txt
```
