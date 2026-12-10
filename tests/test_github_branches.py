import json
import unittest
from unittest.mock import Mock, call, patch

import requests

from exception.exceptionmodel import UnexpectedException
from github.githubclient import GitHubClient
from github.githubmodel import GitHubSearchPullRequest
from jira.dev_summary_panel_model import GitHubBranch
from jira.jiramodel import Issue
from script import check_github as checker


def issue(key, issue_id):
    return Issue.from_dict({'key': key, 'id': issue_id, 'fields': {'summary': key}})


def panel(*providers):
    return {'data': {'developmentInformation': {'details': {'instanceTypes': list(providers)}}}}


def github_repo(branches):
    return {
        'id': 'com.github.integration.production',
        'devStatusErrorMessages': [],
        'repository': [{'name': 'org/repo', 'branches': branches}],
    }


class BranchCheckTests(unittest.TestCase):
    def test_only_live_branches_without_any_linked_pr_are_flagged(self):
        branches = [
            {'name': name, 'pullRequests': [{'status': status} for status in statuses]}
            for name, statuses in [
                ('mixed', ['MERGED', 'OPEN']), ('none', []), ('gone', []), ('open', ['OPEN']), ('closed', ['DECLINED'])
            ]
        ]
        response = panel(github_repo(branches), {'id': 'cloud-providers'})
        with (
            patch.object(checker.jira_client, 'invoke_graphql', return_value=response) as graphql,
            patch.object(checker.github_client, 'branch_exists', side_effect=[True, False]) as exists,
        ):
            result = checker.nest_check_non_merge_branches(issue('TEST-1', '101'))

        self.assertEqual(exists.call_args_list, [call('org/repo', 'none'), call('org/repo', 'gone')])
        self.assertEqual(result, {GitHubBranch('org/repo', 'none')})
        payload = graphql.call_args.args[0]
        self.assertEqual(payload.variables, {'issueId': '101'})
        self.assertIn('branches { name pullRequests { status } }', ' '.join(payload.query.split()))

    def test_branch_identity_includes_repository(self):
        provider = github_repo([
            {'name': 'work', 'pullRequests': [{'status': 'OPEN'}]},
            {'name': 'work', 'pullRequests': [{'status': 'MERGED'}]},
        ])
        provider['repository'].append({'name': 'org/other', 'branches': [{'name': 'work', 'pullRequests': []}]})
        with patch.object(checker.jira_client, 'invoke_graphql', return_value=panel(provider)):
            self.assertEqual(checker.jira_client.get_github_branch_pr_statuses('101'), {
                GitHubBranch('org/repo', 'work'): {'OPEN', 'MERGED'},
                GitHubBranch('org/other', 'work'): set(),
            })

    def test_partial_or_failed_panel_is_not_treated_as_clean(self):
        for response in [
            {'errors': [{'message': 'denied'}], **panel()},
            panel({**github_repo([]), 'devStatusErrorMessages': ['sync failed']}),
            panel(github_repo([{'name': 'missing-pr-data'}])),
            {'data': None},
        ]:
            with self.subTest(response=response), patch.object(checker.jira_client, 'invoke_graphql',
                                                               return_value=response):
                with self.assertRaises(UnexpectedException):
                    checker.nest_check_non_merge_branches(issue('TEST-1', '101'))

    def test_heading_branches_are_reported_on_the_current_ticket_after_pr_lookup(self):
        ticket, heading = issue('TEST-2', '102'), issue('TEST-1', '101')
        with (
            patch.object(checker, 'fetch_tickets', return_value=[ticket]),
            patch.object(checker, 'find_heading_ticket', side_effect=lambda t: heading.key if t == ticket else None),
            patch.object(checker.jira_client, 'fetch_issue', return_value=heading),
            patch.object(checker, 'search_open_prs_from_github') as search_prs,
            patch.object(checker.jira_client, 'get_github_branch_pr_statuses',
                         return_value={GitHubBranch('org/repo', 'work'): set()}) as fetch_branches,
            patch.object(checker.github_client, 'branch_exists', return_value=True),
            patch.object(checker, 'do_transition') as transition,
            patch.object(checker, 'add_comment') as comment,
            patch.object(checker, 'print_conclusion') as report,
        ):
            self.assertTrue(checker.check_for_github())
        search_prs.assert_not_called()
        fetch_branches.assert_called_once_with(heading.id)
        transition.assert_called_once_with(ticket.key)
        comment.assert_called_once_with(ticket, checker.GitHubFindings([], {GitHubBranch('org/repo', 'work')}))
        report.assert_called_once_with(['TEST-2'], [])

    def test_nested_branch_lookup_stops_at_first_finding_or_falls_back_to_current_ticket(self):
        current, middle, oldest = issue('TEST-3', '103'), issue('TEST-2', '102'), issue('TEST-1', '101')
        headings = {current.key: middle.key, middle.key: oldest.key}
        tickets = {t.key: t for t in (oldest, middle)}
        branch = GitHubBranch('org/repo', 'work')
        for match, expected in [(oldest, [oldest]), (middle, [oldest, middle]), (current, [oldest, middle, current])]:
            with (
                self.subTest(match=match.key),
                self.assertLogs(level='INFO') as logs,
                patch.object(checker, 'find_heading_ticket', side_effect=lambda t: headings.get(t.key)),
                patch.object(checker.jira_client, 'fetch_issue', side_effect=tickets.__getitem__),
                patch.object(checker.jira_client, 'get_github_branch_pr_statuses',
                             side_effect=lambda issue_id: {branch: set()} if issue_id == match.id else {}) as lookup,
                patch.object(checker.github_client, 'branch_exists', return_value=True),
            ):
                self.assertEqual(checker.nest_check_non_merge_branches(current), {branch})
                self.assertEqual(lookup.call_args_list, [call(t.id) for t in expected])
                messages = [record.getMessage() for record in logs.records]
                self.assertTrue(messages[0].startswith('[TEST-3 -> TEST-2]'))
                self.assertTrue(messages[1].startswith('[TEST-2 -> TEST-1]'))
                finding_label = {'101': 'TEST-1 -> TEST-2', '102': 'TEST-2 -> TEST-3', '103': 'TEST-3'}[match.id]
                self.assertTrue(messages[-1].startswith(f'[{finding_label}] Confirmed GitHub branch'))

    def test_open_pr_finding_skips_branch_check_and_triggers_actions_once(self):
        ticket = issue('TEST-1', '101')
        pr = GitHubSearchPullRequest.from_dict({'html_url': 'https://github.com/org/repo/pull/1'})
        actions = Mock()
        with (
            patch.object(checker, 'fetch_tickets', return_value=[ticket]),
            patch.object(checker, 'nest_check_open_prs', actions.check_prs),
            patch.object(checker, 'nest_check_non_merge_branches', actions.check_branches),
            patch.object(checker, 'do_transition', actions.transition),
            patch.object(checker, 'add_comment', actions.comment),
            patch.object(checker, 'print_conclusion', actions.report),
        ):
            actions.check_prs.return_value = [pr]
            self.assertTrue(checker.check_for_github())
        self.assertEqual(actions.mock_calls, [
            call.check_prs(ticket, None), call.transition(ticket.key),
            call.comment(ticket, checker.GitHubFindings([pr], set())), call.report([ticket.key], []),
        ])

    def test_clean_or_incomplete_check_does_not_modify_jira(self):
        ticket = issue('TEST-1', '101')
        for error in [None, UnexpectedException('branch lookup failed')]:
            with (
                self.subTest(error=error),
                patch.object(checker, 'fetch_tickets', return_value=[ticket]),
                patch.object(checker, 'nest_check_open_prs', return_value=[]),
                patch.object(checker, 'nest_check_non_merge_branches', return_value=set(), side_effect=error),
                patch.object(checker, 'do_transition') as transition,
                patch.object(checker, 'add_comment') as comment,
                patch.object(checker, 'print_conclusion') as report,
            ):
                self.assertEqual(checker.check_for_github(), error is None)
                transition.assert_not_called()
                comment.assert_not_called()
                report.assert_called_once_with([], [ticket.key] if error else [])

    def test_comment_contains_only_the_relevant_findings(self):
        ticket = issue('TEST-1', '101')
        url = 'https://github.com/org/repo/pull/1'
        pr = GitHubSearchPullRequest.from_dict({'html_url': url})
        branch = GitHubBranch('org/repo', 'topic')
        for prs, branches in [([pr], set()), ([], {branch}), ([pr], {branch})]:
            with (
                self.subTest(prs=bool(prs), branches=bool(branches)),
                patch.object(checker.jira_client, 'fetch_myself', return_value=Mock(display_name='Bot')),
                patch.object(checker.jira_client, 'add_comment') as post,
            ):
                checker.add_comment(ticket, checker.GitHubFindings(prs, branches))
                post.assert_called_once()
                key, body = post.call_args.args
                self.assertEqual(key, ticket.key)
                text = json.dumps(body)
                self.assertEqual(url in text, bool(prs))
                self.assertEqual('Open pull requests' in text, bool(prs))
                self.assertEqual('Repository:' in text, bool(branches))
                self.assertEqual('"text": "org/repo"' in text, bool(branches))
                self.assertEqual('Branch:' in text, bool(branches))
                self.assertEqual('"text": "topic"' in text, bool(branches))
                instructions = [item['content'][0]['content'][0]['text'] for item in body['content'][-1]['content']]
                expected = [
                    'Check the PR status on GitHub;',
                    'Or, consider to convert the PR into DRAFT;',
                ] if prs else ['Review the items listed above before marking the ticket complete;']
                self.assertEqual(instructions[:len(expected)], expected)


class GitHubBranchLookupTests(unittest.TestCase):
    def setUp(self):
        self.client = GitHubClient('test-token')

    @patch('github.githubclient.requests.get')
    def test_exact_name_including_slashes_and_renames(self, get):
        name = 'feature/TEST-1#fix'
        get.return_value.json.return_value = {'name': name}
        self.assertTrue(self.client.branch_exists('org/repo', name))
        self.assertEqual(get.call_args.args[0], 'https://api.github.com/repos/org/repo/branches/feature%2FTEST-1%23fix')
        self.assertEqual(get.call_args.kwargs['headers']['Authorization'], 'token test-token')
        get.return_value.json.return_value = {'name': 'renamed'}
        self.assertFalse(self.client.branch_exists('org/repo', name))

    @patch('github.githubclient.requests.get')
    def test_not_found_is_only_absent_if_branches_are_readable(self, get):
        missing = Mock(status_code=404)
        readable = Mock(status_code=200)
        get.side_effect = [missing, readable]
        self.assertFalse(self.client.branch_exists('org/repo', 'gone'))
        self.assertEqual(get.call_args.args[0], 'https://api.github.com/repos/org/repo/branches')

        missing.raise_for_status.side_effect = requests.HTTPError('not found')
        get.side_effect = [missing, missing]
        with self.assertRaises(requests.HTTPError):
            self.client.branch_exists('org/private', 'work')

    @patch('github.githubclient.requests.get')
    def test_rate_limit_is_not_a_missing_branch(self, get):
        get.return_value.status_code = 403
        get.return_value.raise_for_status.side_effect = requests.HTTPError('rate limit')
        with self.assertRaises(requests.HTTPError):
            self.client.branch_exists('org/repo', 'work')
        get.assert_called_once()
