"""Unit tests for release.py's audit gate — the parts that need no repo.

    python3 -m unittest skills/play-release/scripts/test_release.py      (from dotfiles)
    python3 -m unittest test_release                                     (from scripts/)

git is replaced by a fake that answers from a table, so nothing here touches a checkout —
except FoldTrackerCommits, which runs real git in a throwaway temp repo.
"""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import release  # noqa: E402
from errors import Stop, Wait  # noqa: E402

AUDIT = {'last_audit_sha': '294c6f3b', 'paths': ['mobile/lib'], 'max_commits': 250,
         'max_lines_changed': 6000}


def ctx(audit=AUDIT):
    gates = {'priv1': {}, **({'audit': audit} if audit is not None else {})}
    return SimpleNamespace(cfg={'gates': gates, 'app': {'marker_grep': '^Version '}}, version='1.0b20',
                           tag='v1.0b20', wt=lambda rel='': Path('/repo'))


class FakeGit:
    """Answers the git calls the audit gate makes."""

    def __init__(self, head='aaaaaaaa', ancestor=True, commits=0, numstat='', changed=None):
        self.head, self.ancestor, self.commits, self.numstat = head, ancestor, commits, numstat
        self.changed = changed or {}            # review sha -> files changed under paths since it

    def __call__(self, repo, *args, check=True):
        if args[:2] == ('rev-parse', '--short=8'):
            return self.head
        if args[0] == 'rev-list' and '--not' in args:
            return '0' if self.ancestor else '3'
        if args[0] == 'rev-list':
            return str(self.commits)
        if args[0] == 'log' and '--numstat' in args:
            return self.numstat
        if args[0] == 'log' and '--grep' in args:
            return '1111aaaa22223333 Version 1.0b19'
        if args[0] == 'diff':
            return self.changed.get(args[2], '')
        if args[0] == 'tag':
            return 'v1.0b19'
        raise AssertionError(f'unexpected git call: {args}')


class Tracker:
    def __init__(self, section_body=None):
        self.lines = [] if section_body is None else [release.REVIEW_HEADER, '', *section_body.splitlines()]
        self.body = section_body or ''

    def section(self, header):
        assert header == release.REVIEW_HEADER
        return self.body


class BaselineRef(unittest.TestCase):
    TAGS = 'v1.1b3\nv1.1b2\nv1.0\nv1.0b25'

    def base(self, version, tags=TAGS):
        fake = FakeGit()
        context = SimpleNamespace(cfg={'app': {'marker_grep': '^Version '}}, version=version,
                                  tag=f'v{version}', wt=lambda rel='': Path('/repo'))
        answer = lambda repo, *args, check=True: tags if args[0] == 'tag' else fake(repo, *args)
        with mock.patch.object(release, 'git', answer):
            return release.baseline_ref(context)

    def test_a_beta_is_measured_from_the_previous_marker(self):
        self.assertEqual(self.base('1.1b4'), '1111aaaa')

    def test_a_release_is_measured_from_the_last_release_past_any_beta_tag(self):
        self.assertEqual(self.base('1.1'), 'v1.0')

    def test_a_release_is_never_measured_from_its_own_tag(self):
        self.assertEqual(self.base('1.0', 'v1.0\nv0.9'), 'v0.9')

    def test_a_first_release_falls_back_to_the_marker(self):
        self.assertEqual(self.base('1.0', ''), '1111aaaa')


class TagPush(unittest.TestCase):
    def run_step(self, version):
        calls = []

        def fake(repo, *args, check=True):
            calls.append(args)
            return ''

        context = SimpleNamespace(version=version, tag=f'v{version}', rc=f'rc/{version}',
                                  wt=lambda rel='': Path('/repo'))
        tracker = SimpleNamespace(evidence=lambda n: 'app.aab @ aaaaaaaa')
        with mock.patch.object(release, 'git', fake), mock.patch.object(release, 'require_worktree'), \
                mock.patch.object(release, 'head', return_value='aaaaaaaa'), \
                mock.patch.object(release, 'release_unmoved'), mock.patch.object(release, 'detached', return_value=False):
            return release.step_tag_push(context, tracker), calls

    def test_a_beta_pushes_its_branch_and_makes_no_tag(self):
        out, calls = self.run_step('1.1b1')
        self.assertEqual(out, 'beta, no tag: marker aaaaaaaa; rc/1.1b1 pushed')
        self.assertEqual(calls, [('push', 'origin', 'HEAD:refs/heads/rc/1.1b1')])

    def test_a_real_release_is_tagged_and_pushed(self):
        out, calls = self.run_step('1.1')
        self.assertEqual(out, 'v1.1 → aaaaaaaa; rc/1.1 and tag pushed')
        self.assertIn(('tag', '-a', 'v1.1', '-m', 'Release 1.1', 'aaaaaaaa'), calls)
        self.assertIn(('push', 'origin', 'refs/tags/v1.1'), calls)


class ComplianceTracker:
    def __init__(self, body=''):
        self.lines = [release.COMPLIANCE_HEADER] if body else []
        self.body = body

    def section(self, header):
        assert header == release.COMPLIANCE_HEADER
        return self.body


class ComplianceGate(unittest.TestCase):
    CHECK = '- `bbbbbbbb` — billing changed; https://example.com/rule read 2026-11-02 (2026-11-02)'

    def ctx(self):
        context = ctx()
        context.cfg['gates']['compliance'] = {'paths': ['mobile/lib/services/billing']}
        return context

    def run_gate(self, body='', context=None, **fake):
        with mock.patch.object(release, 'git', FakeGit(**fake)):
            return release.compliance_gate(context or self.ctx(), ComplianceTracker(body))

    def test_no_store_surface_changed_passes_without_a_check(self):
        self.assertEqual(self.run_gate(), 'compliance: no store surface changed since 1111aaaa')

    def test_a_surface_changed_with_no_check_stops_and_names_the_files(self):
        with self.assertRaises(Stop) as cm:
            self.run_gate(changed={'1111aaaa': 'mobile/lib/services/billing/a.dart'})
        self.assertEqual(cm.exception.what, 'A store check is owed')
        self.assertIn('mobile/lib/services/billing/a.dart', cm.exception.why)
        self.assertIn('release.py compliance 1.0b20', cm.exception.fix)

    def test_a_check_at_head_passes(self):
        out = self.run_gate(self.CHECK, head='bbbbbbbb', changed={'1111aaaa': 'a.dart'})
        self.assertEqual(out, 'store check @ bbbbbbbb')

    def test_a_check_behind_head_with_nothing_changed_since_passes(self):
        out = self.run_gate(self.CHECK, head='aaaaaaaa', changed={'1111aaaa': 'a.dart', 'bbbbbbbb': ''})
        self.assertEqual(out, 'store check @ bbbbbbbb; no store surface changed up to aaaaaaaa')

    def test_a_check_behind_head_with_the_surface_changed_since_stops(self):
        with self.assertRaises(Stop):
            self.run_gate(self.CHECK, head='aaaaaaaa', changed={'1111aaaa': 'a.dart', 'bbbbbbbb': 'a.dart'})

    def test_an_entry_citing_no_page_does_not_count(self):
        with self.assertRaises(Stop):
            self.run_gate('- `bbbbbbbb` — looked fine to me (2026-11-02)', head='bbbbbbbb',
                          changed={'1111aaaa': 'a.dart'})

    def test_evidence_must_cite_a_page(self):
        self.assertIn('cites no page', release.not_a_store_check('checked it, all good'))
        self.assertIsNone(release.not_a_store_check('https://example.com/rule read 2026-11-02'))

    def test_a_project_with_no_paths_is_skipped(self):
        self.assertEqual(self.run_gate(context=ctx()), 'compliance gate: not configured')

    def test_the_cut_runs_both_gates(self):
        with mock.patch.object(release, 'audit_gate', return_value='audit ok'), \
                mock.patch.object(release, 'compliance_gate', side_effect=Stop('owed', 'why', 'fix')):
            with self.assertRaises(Stop):
                release.cut_gates(self.ctx(), None)


class NumstatLines(unittest.TestCase):
    def test_sums_insertions_and_deletions(self):
        self.assertEqual(release.numstat_lines('10\t2\ta.dart\n\n3\t0\tb.dart\n'), 15)

    def test_binary_files_count_as_none(self):
        self.assertEqual(release.numstat_lines('-\t-\timg.png\n4\t1\tc.dart'), 5)


class CadenceVerdict(unittest.TestCase):
    def test_at_both_limits_passes(self):
        out = release.cadence_verdict(250, 6000, AUDIT, '294c6f3b')
        self.assertEqual(out, 'audit cadence: 250 commits, 6,000 lines since 294c6f3b (limits 250 / 6,000)')

    def test_one_commit_over_stops(self):
        with self.assertRaises(Stop) as cm:
            release.cadence_verdict(251, 10, AUDIT, '294c6f3b')
        self.assertEqual(cm.exception.what, 'A scored re-audit is owed')
        self.assertIn('251 commits / 10 lines under mobile/lib since the audit at 294c6f3b', cm.exception.why)

    def test_one_line_over_stops(self):
        with self.assertRaises(Stop):
            release.cadence_verdict(1, 6001, AUDIT, '294c6f3b')


class AuditCadence(unittest.TestCase):
    def test_measures_commits_and_churn_under_the_paths(self):
        with mock.patch.object(release, 'git', FakeGit(commits=112, numstat='2000\t340\tx.dart')):
            self.assertEqual(release.audit_cadence(ctx()),
                             'audit cadence: 112 commits, 2,340 lines since 294c6f3b (limits 250 / 6,000)')

    def test_churn_over_the_limit_stops(self):
        with mock.patch.object(release, 'git', FakeGit(commits=40, numstat='5000\t1500\tx.dart')):
            with self.assertRaises(Stop) as cm:
                release.audit_cadence(ctx())
        self.assertIn('6,500 lines', cm.exception.why)

    def test_audit_off_this_branch_stops(self):
        with mock.patch.object(release, 'git', FakeGit(ancestor=False)):
            with self.assertRaises(Stop) as cm:
                release.audit_cadence(ctx())
        self.assertEqual(cm.exception.what, 'The last audit is not on this branch')

    def test_unreadable_sha_stops(self):
        with self.assertRaises(Stop):
            release.audit_sha({'last_audit_sha': 12345678.5})


class DeltaReviewLines(unittest.TestCase):
    def test_parses_the_lines_cmd_review_writes(self):
        body = ('- `aaaaaaaa` — /code-review high v1.0b19..HEAD: 3 findings, 3 fixed (2026-10-26)\n'
                'free text that is not an entry\n'
                '- `bbbbbbbb` — re-review after the fix (2026-10-27)')
        self.assertEqual([sha for sha, _ in release.delta_reviews(body)], ['aaaaaaaa', 'bbbbbbbb'])
        self.assertEqual(release.delta_reviews(body)[1][1], 're-review after the fix (2026-10-27)')

    def test_placeholder_has_no_entries(self):
        self.assertEqual(release.delta_reviews('_None._'), [])


class DeltaReviewOk(unittest.TestCase):
    def run_gate(self, body, **fake):
        with mock.patch.object(release, 'git', FakeGit(**fake)):
            return release.delta_review_ok(ctx(), Tracker(body))

    def test_review_at_head_passes(self):
        out = self.run_gate('- `aaaaaaaa` — v1.0b19..HEAD reviewed (2026-10-26)', head='aaaaaaaa')
        self.assertEqual(out, 'delta review @ aaaaaaaa')

    def test_review_behind_head_with_no_code_change_passes(self):
        out = self.run_gate('- `bbbbbbbb` — v1.0b19..HEAD reviewed (2026-10-26)', head='aaaaaaaa', changed={'bbbbbbbb': ''})
        self.assertEqual(out, 'delta review @ bbbbbbbb; nothing under mobile/lib changed up to aaaaaaaa')

    def test_review_behind_head_with_code_change_stops(self):
        with self.assertRaises(Stop) as cm:
            self.run_gate('- `bbbbbbbb` — v1.0b19..HEAD reviewed (2026-10-26)', head='aaaaaaaa',
                          changed={'bbbbbbbb': 'mobile/lib/a.dart'})
        self.assertEqual(cm.exception.what, 'The delta review is missing or stale')
        self.assertIn('Review 1111aaaa..HEAD', cm.exception.fix)
        self.assertIn('release.py review 1.0b20', cm.exception.fix)

    def test_newest_matching_entry_wins(self):
        body = '- `cccccccc` — /code-review high, old (2026-10-20)\n- `bbbbbbbb` — /code-review high, new (2026-10-26)'
        out = self.run_gate(body, head='aaaaaaaa', changed={'cccccccc': 'mobile/lib/a.dart', 'bbbbbbbb': ''})
        self.assertTrue(out.startswith('delta review @ bbbbbbbb'))

    def test_no_entry_stops(self):
        with self.assertRaises(Stop) as cm:
            self.run_gate('_None._')
        self.assertIn('no entry', cm.exception.why)

    def test_tracker_without_the_section_stops(self):
        with self.assertRaises(Stop):
            self.run_gate(None)

    def test_a_re_audit_at_head_is_not_a_delta_review(self):
        with self.assertRaises(Stop) as cm:
            self.run_gate('- `aaaaaaaa` — structural re-audit, score 4.3 (2026-10-26)', head='aaaaaaaa')
        self.assertIn('names a diff review', cm.exception.why)

    def test_an_older_diff_review_still_counts_past_a_newer_re_audit(self):
        body = ('- `bbbbbbbb` — v1.0b19..bbbbbbbb reviewed (2026-10-25)\n'
                '- `aaaaaaaa` — re-audit, score 4.3 (2026-10-26)')
        out = self.run_gate(body, head='aaaaaaaa', changed={'bbbbbbbb': ''})
        self.assertTrue(out.startswith('delta review @ bbbbbbbb'))


class NotADiffReview(unittest.TestCase):
    def test_a_range_of_tags_or_shas_is_a_diff_review(self):
        for evidence in ('fresh agent, clean-code rubric, v1.0b19..HEAD: 2 findings fixed',
                         'read 17ef2032..513ae88f, nothing found', 'v1.0b19...v1.0b20 diff read'):
            self.assertIsNone(release.not_a_diff_review(evidence), evidence)

    def test_a_code_review_run_is_a_diff_review(self):
        self.assertIsNone(release.not_a_diff_review('/code-review high: 4 findings, 4 fixed'))

    def test_a_structural_re_audit_is_refused(self):
        problem = release.not_a_diff_review('structural re-audit 17ef2032: score 4.3, 2 findings')
        self.assertIn('names no diff review', problem)
        self.assertIn('<sha|tag>..<sha|tag>', problem)
        self.assertIn('re-audit or a score is not one', problem)

    def test_an_ellipsis_is_not_a_range(self):
        self.assertIsNotNone(release.not_a_diff_review('re-audit done... score holds at 4.3'))


class NotConfigured(unittest.TestCase):
    def test_every_half_is_skipped_without_gates_audit(self):
        def no_git(*_args, **_kw):
            raise AssertionError('git must not run when the gate is not configured')
        with mock.patch.object(release, 'git', no_git):
            self.assertEqual(release.audit_cadence(ctx(None)), 'audit gate: not configured')
            self.assertEqual(release.delta_review_ok(ctx(None), None), 'audit gate: not configured')
            self.assertEqual(release.audit_gate(ctx(None), None), 'audit gate: not configured')


class Step12(unittest.TestCase):
    def test_numbering_is_unchanged(self):
        self.assertEqual(len(release.STEPS), 24)
        self.assertEqual(release.STEP_NO['cut'], 12)
        self.assertIn('after the audit gate (cadence + delta review)', release.STEPS[11][1])


class SignInDirections(unittest.TestCase):
    """The operator can reach App access from the guide alone (Jorge, 2026-10-28)."""

    def guide(self):
        c = SimpleNamespace(cfg={'app': {'name': 'PRAY'},
                                 'manual': {'sign_in': {'name': 'PRAY+ reviewer code', 'limit': 500,
                                                        'code_length': 20}}})
        with mock.patch.object(release, 'require_worktree'), \
                mock.patch.object(release, 'changed_inputs', return_value=[]), \
                mock.patch.object(release, 'state_rows', return_value=[]), \
                mock.patch.object(release, 'sign_in_text', return_value='Enter <REVIEWER CODE>'):
            with self.assertRaises(Wait) as w:
                release.step_sign_in(c, None)
        return w.exception.guide

    def test_names_the_menu_path_and_the_search_shortcut(self):
        g = self.guide()
        self.assertIn('Policy and programs → App content', g)
        self.assertIn('"App access" in the search bar', g)
        self.assertIn('Actioned', g)

    def test_edits_the_existing_entry_before_adding_one(self):
        g = self.guide()
        self.assertIn('if "PRAY+ reviewer code" is listed, open it with the', g)
        self.assertIn('+ Add instructions', g)

    def test_saving_is_not_sending_for_review(self):
        self.assertIn(f'Do NOT\n         click "Send for review" here; that is step {release.STEP_NO["publish"]}',
                      self.guide())


if __name__ == '__main__':
    unittest.main()


class CiWaiver(unittest.TestCase):
    WAIVER = {'until': '2026-11-01', 'reason': 'Actions minutes spent (operator)'}
    URL = 'https://github.com/o/r/actions/runs/1'
    LOCAL = '3866 passed, 16 skipped @ 513ae88f'

    def verdict(self, waiver=WAIVER, today='2026-10-27', never_started=True, local=LOCAL):
        import datetime as dt
        return release.ci_waiver_verdict(waiver, dt.date.fromisoformat(today), never_started, self.URL, local)

    def test_a_refused_run_is_waived_with_the_local_suite_as_evidence(self):
        v = self.verdict()
        self.assertIn('no job ran', v)
        self.assertIn(self.URL, v)
        self.assertIn('local 3866 passed, 16 skipped @ 513ae88f', v)
        self.assertIn('until 2026-11-01', v)

    def test_a_run_that_started_and_failed_is_never_waived(self):
        self.assertIsNone(self.verdict(never_started=False))

    def test_no_waiver_configured_means_no_waiver(self):
        self.assertIsNone(self.verdict(waiver=None))

    def test_the_waiver_lapses_on_its_date(self):
        self.assertIsNone(self.verdict(today='2026-11-01'))

    def test_without_a_local_suite_result_nothing_is_waived(self):
        self.assertIsNone(self.verdict(local=''))


class PolicyWaiver(unittest.TestCase):
    WAIVER = {'betas_of': '1.3', 'reason': 'site follows production until 1.3 (operator)'}
    DIFFERENCE = 'in-app: …children under 16 changes…\nsite repo: …children under 13 changes…'

    def verdict(self, version='1.3b6', waiver=WAIVER):
        return release.policy_waiver_verdict(waiver, version, self.DIFFERENCE)

    def test_a_beta_of_the_waived_line_passes_and_records_the_difference_on_one_line(self):
        v = self.verdict()
        self.assertIn('waived for the 1.3 betas', v)
        self.assertIn('site follows production until 1.3', v)
        self.assertIn('children under 16', v)
        self.assertIn('children under 13', v)
        self.assertNotIn('\n', v)

    def test_the_release_itself_is_never_waived(self):
        self.assertIsNone(self.verdict(version='1.3'))

    def test_another_lines_betas_are_never_waived(self):
        self.assertIsNone(self.verdict(version='1.4b1'))
        self.assertIsNone(self.verdict(version='1.30b1'))

    def test_no_waiver_configured_means_no_waiver(self):
        self.assertIsNone(self.verdict(waiver=None))


class UpdatePriorityTracker:
    def __init__(self, *priority_lines):
        self.lines = ['## Upload settings', '', *priority_lines]
        self.path = Path('docs/releases/1.0b20.md')

    def section(self, header):
        return 'Fixes for you.'


class UpdatePriorityLine(unittest.TestCase):
    def test_the_written_values_are_read(self):
        for written in (0, 5):
            tracker = UpdatePriorityTracker(f'In-app update priority: {written}')
            self.assertEqual(release.update_priority(tracker), written)

    def test_a_missing_line_means_ordinary(self):
        self.assertEqual(release.update_priority(UpdatePriorityTracker()), 0)

    def test_anything_but_a_whole_number_0_to_5_stops(self):
        for written in ('6', '-1', 'high', ''):
            with self.assertRaises(Stop, msg=written):
                release.update_priority(UpdatePriorityTracker(f'In-app update priority: {written}'))


class UploadStepPriority(unittest.TestCase):
    CFG = {'app': {'package': 'com.example'},
           'play': {'release_notes_language': 'en-US', 'release_notes_limit': 500,
                    'upload_track': 'internal', 'upload_status': 'completed'},
           'build': {'aab': 'app.aab'}}

    def run_step(self, tracker, client):
        context = SimpleNamespace(cfg=self.CFG, version='1.0b20', wt=lambda rel='': Path('/repo'),
                                  local_value=lambda key: '/key.json')
        with mock.patch.dict(sys.modules, {'play_api': SimpleNamespace(PlayClient=client)}):
            return release.step_upload(context, tracker)

    def test_an_invalid_priority_stops_before_any_play_call(self):
        client = mock.Mock(side_effect=AssertionError('Play must not be reached'))
        with self.assertRaises(Stop):
            self.run_step(UpdatePriorityTracker('In-app update priority: 6'), client)
        client.assert_not_called()

    def test_the_priority_reaches_the_upload_and_the_summary(self):
        client = mock.Mock()
        client.return_value.upload_to_track.return_value = 'edit committed'
        summary = self.run_step(UpdatePriorityTracker('In-app update priority: 4'), client)
        self.assertEqual(client.return_value.upload_to_track.call_args.kwargs['in_app_update_priority'], 4)
        self.assertIn('in-app update priority 4', summary)


class PlayRequestPriority(unittest.TestCase):
    """The release dict PlayClient PUTs carries the priority."""

    def client(self, track_releases):
        import play_api
        client = play_api.PlayClient.__new__(play_api.PlayClient)
        client.package = 'com.example'
        calls = []

        def call(method, url, **kwargs):
            calls.append((method, url, kwargs))
            if method == 'GET' and url.endswith('/bundles'):
                return {'bundles': [{'versionCode': 7}]}
            if method == 'GET':
                return {'releases': track_releases}
            return {'id': 'edit-1'}
        client._call = call
        return client, calls

    def put_release(self, calls):
        puts = [kwargs for method, _url, kwargs in calls if method == 'PUT']
        self.assertEqual(len(puts), 1)
        return puts[0]['json']['releases'][0]

    def test_upload_puts_the_priority_on_the_release(self):
        client, calls = self.client([])
        client.upload_to_track(Path('app.aab'), 7, 'internal', '1.0b20', 'completed',
                               {'en-US': 'Fixes.'}, False, in_app_update_priority=5)
        self.assertEqual(self.put_release(calls)['inAppUpdatePriority'], 5)

    def test_promote_copies_the_source_releases_priority(self):
        source = [{'versionCodes': ['7'], 'releaseNotes': [], 'inAppUpdatePriority': 3}]
        client, calls = self.client(source)
        with mock.patch.object(client, '_track', side_effect=[{'releases': source}, {'releases': []}]):
            client.promote(7, 'internal', 'production', '1.0b20', 1.0, False)
        self.assertEqual(self.put_release(calls)['inAppUpdatePriority'], 3)

    def test_promote_of_an_unprioritised_release_sends_zero(self):
        source = [{'versionCodes': ['7'], 'releaseNotes': []}]
        client, calls = self.client(source)
        with mock.patch.object(client, '_track', side_effect=[{'releases': source}, {'releases': []}]):
            client.promote(7, 'internal', 'production', '1.0b20', 1.0, False)
        self.assertEqual(self.put_release(calls)['inAppUpdatePriority'], 0)


class PolicyGate(unittest.TestCase):
    SITE = '---\ntitle: x\n---\n\n## What the app stores\n\nYour answers stay on the phone.\n'
    PAGE = '<html><body><h2>What the app stores</h2><p>Your answers stay on the phone.</p>' \
           '<h2>Contact</h2><p>pray@example.com</p></body></html>'
    CONTACT = '\n## Contact\n\npray@example.com\n'

    def gate(self, in_app_md, ends_at='## Contact', site=SITE, waiver=None, version='1.3b6', page=PAGE):
        import tempfile
        tmp = Path(tempfile.mkdtemp())
        (tmp / 'policy.md').write_text(in_app_md)
        pol = {'url': 'https://example.com/privacy/', 'in_app': 'policy.md', 'site_repo': 'o/site',
               'site_path': 'privacy.md', 'body_starts_at': '## What the app stores'}
        if ends_at:
            pol['in_app_ends_at'] = ends_at
        cfg = {'policy': pol, 'gates': {'policy_waiver': waiver}} if waiver else {'policy': pol}
        c = SimpleNamespace(cfg=cfg, version=version, wt=lambda rel='': tmp / rel)
        page = SimpleNamespace(status_code=200, text=page)
        with mock.patch.object(release, 'sh', return_value=site), \
                mock.patch('requests.get', return_value=page):
            return release.gate_policy(c)

    def body(self, extra=''):
        return '# Privacy\n\n## What the app stores\n\nYour answers stay on the phone.\n' + extra

    def test_the_apps_own_contact_section_does_not_count_as_a_difference(self):
        self.assertIn('in-app = site repo = deployed', self.gate(self.body(self.CONTACT)))

    def test_without_the_setting_the_contact_section_is_a_difference(self):
        with self.assertRaises(Stop):
            self.gate(self.body(self.CONTACT), ends_at=None)

    def test_a_sentence_only_the_app_has_still_stops_the_release(self):
        with self.assertRaises(Stop):
            self.gate(self.body('Veil mode is drawn by the app.\n' + self.CONTACT))

    def test_the_word_contact_in_running_text_does_not_cut_the_body(self):
        extra = 'You can contact us.\n## Contact us later\n\nMore text only the app has.\n'
        with self.assertRaises(Stop):
            self.gate(self.body(extra))

    WAIVER = {'betas_of': '1.3', 'reason': 'site follows production until 1.3 (operator)'}

    def test_a_waived_beta_passes_with_the_difference_in_its_evidence(self):
        evidence = self.gate(self.body('Only for those 16 and over.\n' + self.CONTACT), waiver=self.WAIVER)
        self.assertIn('waived for the 1.3 betas', evidence)
        self.assertIn('16 and over', evidence)
        self.assertIn('site repo = deployed', evidence)

    def test_the_waived_release_itself_still_stops(self):
        with self.assertRaises(Stop):
            self.gate(self.body('Only for those 16 and over.\n' + self.CONTACT), waiver=self.WAIVER, version='1.3')

    def test_a_waived_beta_still_stops_on_a_stale_deployed_page(self):
        stale = '<html><body><h2>What the app stores</h2><p>Your answers leave the phone.</p></body></html>'
        with self.assertRaises(Stop) as cm:
            self.gate(self.body('Only for those 16 and over.\n' + self.CONTACT), waiver=self.WAIVER, page=stale)
        self.assertEqual(cm.exception.what, 'Deployed policy is stale')


class ReleaseAtMarker(unittest.TestCase):
    """A real release reaches Play with its bare version (operator, 2026-11-24)."""

    def test_a_release_past_its_marker_is_refused(self):
        with self.assertRaises(Stop) as cm:
            release.require_release_at_marker('1.1', '3cc8926e', 'e10ee9d6aaaa')
        self.assertIn('1.1+<sha>', cm.exception.why)

    def test_a_release_at_its_marker_passes(self):
        release.require_release_at_marker('1.2', 'abcd1234', 'abcd1234ffff')

    def test_a_beta_past_its_marker_still_builds_with_its_sha(self):
        release.require_release_at_marker('1.1b5', 'a7e462fe', '335d5815')

    def test_the_build_step_refuses_before_spending_the_build(self):
        c = SimpleNamespace(version='1.1', wt=lambda rel='': Path('/repo'))
        with mock.patch.object(release, 'require_worktree'), mock.patch.object(release, 'require_clean'), \
                mock.patch.object(release, 'release_unmoved'), \
                mock.patch.object(release, 'marker_sha', return_value='3cc8926e'), \
                mock.patch.object(release, 'head', return_value='e10ee9d6'), \
                mock.patch.object(release, 'testlock') as build:
            with self.assertRaises(Stop):
                release.step_build(c, None)
        build.assert_not_called()


class FoldTrackerCommits(unittest.TestCase):
    """The runner leaves one docs(release) commit per stretch, not one per command (2026-12-07).

    Real git in a temp repo: what is asserted is the history the operator reads.
    """

    def setUp(self):
        import subprocess
        import tempfile
        self.sp = subprocess
        self.root = Path(tempfile.mkdtemp())
        self.repo = self.root / 'app'
        self.repo.mkdir()
        self.run_git('init', '-q', '-b', 'rc/1.3b7')
        self.run_git('config', 'user.email', 't@example.com')
        self.run_git('config', 'user.name', 't')
        (self.repo / 'docs/releases').mkdir(parents=True)
        self.tracker = self.repo / 'docs/releases/1.3b6.md'
        self.state = self.repo / 'docs/releases/play-console-state.md'
        self.write(self.repo / 'README', 'app')
        self.run_git('add', '.')
        self.run_git('commit', '-q', '-m', 'feat: the app')
        self.ctx = SimpleNamespace(repo=self.repo, version='1.3b6', tracker=self.tracker,
                                   state_file=self.state)

    def run_git(self, *args):
        return self.sp.run(['git', '-C', str(self.repo), *args], check=True, capture_output=True,
                           text=True).stdout.strip()

    def write(self, path, text):
        path.write_text(text + '\n')

    def step(self, text, message):
        self.write(self.ctx.tracker, text)
        release.commit_records(self.ctx, message)

    def subjects(self):
        return self.run_git('log', '--format=%s').splitlines()

    def test_commands_in_a_row_leave_one_commit_listing_them_all(self):
        self.step('opened', 'docs(release): open the 1.3b6 release tracker')
        self.step('3 done', 'docs(release): 1.3b6 — steps ✅ through 3')
        self.step('4 done', 'docs(release): 1.3b6 step 4 ✅ (operator)')
        self.assertEqual(self.subjects(), ['docs(release): 1.3b6 step 4 ✅ (operator)', 'feat: the app'])
        self.assertEqual(self.run_git('log', '-1', '--format=%b'),
                         '- docs(release): open the 1.3b6 release tracker\n- docs(release): 1.3b6 — steps ✅ through 3')
        self.assertEqual(self.run_git('show', 'HEAD:docs/releases/1.3b6.md'), '4 done')

    def test_the_marker_between_starts_a_second_commit(self):
        self.step('cut', 'docs(release): 1.3b6 cut at b32c969f')
        self.write(self.repo / 'VERSION', '1.3b6')
        self.run_git('add', 'VERSION')
        self.run_git('commit', '-q', '-m', 'Version 1.3b6')
        self.step('16 done', 'docs(release): 1.3b6 — steps ✅ through 16')
        self.step('17 done', 'docs(release): 1.3b6 — steps ✅ through 17')
        self.assertEqual(self.subjects(), ['docs(release): 1.3b6 — steps ✅ through 17', 'Version 1.3b6',
                                           'docs(release): 1.3b6 cut at b32c969f', 'feat: the app'])

    def test_a_pushed_tracker_commit_is_never_rewritten(self):
        remote = self.root / 'remote.git'
        self.sp.run(['git', 'init', '-q', '--bare', str(remote)], check=True)
        self.step('opened', 'docs(release): open the 1.3b6 release tracker')
        self.run_git('remote', 'add', 'origin', str(remote))
        self.run_git('push', '-q', 'origin', 'rc/1.3b7')
        pushed = self.run_git('rev-parse', 'HEAD')
        self.step('3 done', 'docs(release): 1.3b6 — steps ✅ through 3')
        self.assertEqual(self.run_git('rev-parse', 'HEAD~1'), pushed)
        self.assertEqual(len(self.subjects()), 3)

    def test_another_versions_tracker_commit_is_left_alone(self):
        self.ctx.version = '1.3b7'
        self.step('opened', 'docs(release): 1.3b6 — steps ✅ through 17')
        self.ctx.version, self.ctx.tracker = '1.3', self.repo / 'docs/releases/1.3.md'
        self.step('opened', 'docs(release): open the 1.3 release tracker')
        self.assertEqual(len(self.subjects()), 3)

    def test_the_operators_staged_work_stays_out_of_the_fold(self):
        self.step('opened', 'docs(release): open the 1.3b6 release tracker')
        self.write(self.repo / 'README', 'the operator is mid-edit')
        self.run_git('add', 'README')
        self.step('3 done', 'docs(release): 1.3b6 — steps ✅ through 3')
        self.assertEqual(self.run_git('show', 'HEAD:README'), 'app')
        self.assertEqual(self.run_git('diff', '--cached', '--name-only'), 'README')
        self.assertEqual(self.run_git('show', '--name-only', '--format=', 'HEAD'), 'docs/releases/1.3b6.md')
