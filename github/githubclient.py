from urllib.parse import quote

import requests

from exception.exceptionmodel import UnexpectedException
from .githubmodel import GitHubPullRequest, GitHubSearchIssuesResponse


#### Client ####

class GitHubClient:

    def __init__(self, gh_token):
        self.gh_token = gh_token

    def __create_header(self) -> dict[str, str]:
        return {
            'Authorization': f'token {self.gh_token}',
            'Accept': 'application/vnd.github+json'
        }

    def fetch_pr(self, owner: str, repo: str, pr_number: int) -> GitHubPullRequest:
        url = f'https://api.github.com/repos/{owner}/{repo}/pulls/{pr_number}'

        response = requests.get(url, headers=self.__create_header())
        response.raise_for_status()
        data = response.json()
        return GitHubPullRequest.from_dict(data)

    def branch_exists(self, repo: str, branch_name: str) -> bool:
        url = f'https://api.github.com/repos/{repo}/branches'
        headers = self.__create_header()

        response = requests.get(f'{url}/{quote(branch_name, safe="")}', headers=headers, timeout=10)
        if response.status_code == 404:
            # Private repositories and missing branches can both return 404.
            access = requests.get(url, params={'per_page': 1}, headers=headers, timeout=10)
            access.raise_for_status()
            return False

        response.raise_for_status()
        name = response.json().get('name')
        if not isinstance(name, str) or not name:
            raise UnexpectedException(f"Missing branch name in GitHub response for {repo}:{branch_name}")
        
        return name == branch_name  # A renamed branch can redirect to its new name.

    def search_open_prs(self, organization: str, ticket_key: str) -> GitHubSearchIssuesResponse:
        """Find open (including draft) pull requests in an organization mentioning a JIRA ticket key."""
        url = 'https://api.github.com/search/issues'
        params = {
            'q': f'{ticket_key} is:pr is:open org:{organization}',
            'per_page': 100
        }

        response = requests.get(url, headers=self.__create_header(), params=params)
        response.raise_for_status()
        return GitHubSearchIssuesResponse.from_dict(response.json())
