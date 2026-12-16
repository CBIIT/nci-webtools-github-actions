# Unit coverage dashboard publishing

The reusable workflow [Publish coverage to dashboard Sheet](workflows/publish-coverage.yml)
appends executable-line measurements from CBIIT repositories to a private Google Sheet.
Each app runs its own tests and passes the counts to the workflow with `workflow_call`.

## Data flow and monthly history

For Vitest, the app takes `total.lines.covered` and `total.lines.total` from
`coverage-summary.json`. Other test runners can pass equivalent executable-line
counts. The caller decides which successful test job to depend on. The shared job
checks the CBIIT owner ID and allows pushes and manual runs on the caller's
default branch. It also allows manual runs on `dev` from
`CBIIT/nci-webtools-dccps-seer`. The job checks out the shared repo at the same
commit as its workflow and takes the app repository, branch, commit, and run
identity from GitHub's caller context.

Measurements use `owner/repo|YYYY-MM-01` as the logical repository/month key.
The reporting month comes from the caller's measurement time in
`America/New_York`. The uploader stores `measured_at` in UTC and records
`published_at` separately so reruns of the upload can reuse the measurement.

The uploader appends to the raw `measurements` tab so simultaneous uploads from
different repositories can land independently. A formula
in `monthly` retains the newest dashboard measurement for each repository/month. Repeated
uploads, including retries after ambiguous network failures, can create duplicate
raw rows but never additional logical monthly records. Do not connect the report
to the raw tab: it would double-count runs. Late uploads of older measurements
cannot displace newer measurements. The publisher validates the schema and counts,
retries transient API errors, and fails visibly on permanent publishing errors.

This initial version does not carry forward missing months or backfill old data.
Months without measurements are absent; do not interpret them as zero coverage.
`is_carried_forward` is always false. The raw log grows with CI runs; monitor the
Sheet's size and archive raw history if needed without losing monthly snapshots.

## 1. Create the private Sheet

Enable the Google Sheets API in your Google Cloud project. Create a service
account and share the spreadsheet with its email as **Editor**. Use a dedicated
metrics spreadsheet because Sheets OAuth scope applies at spreadsheet level.

Create two tabs named exactly `measurements` and `monthly`. Paste the following
tab-separated header into cell A1 of **both** tabs (15 columns, A through O):

```text
record_key	month	program	project	repository	branch	covered_lines	total_lines	measured_at	commit_sha	run_id	run_url	published_at	is_carried_forward	run_attempt
```

In `monthly!A2`, paste the formula below using the comma-separator/US Sheet
locale. It selects JPSurv's `master` rows before deduplicating. For other apps,
the shared workflow accepts their default branch.

```text
=IFNA(SORTN(SORT(FILTER(measurements!A2:O,measurements!A2:A<>"",(measurements!E2:E<>"CBIIT/nci-webtools-dccps-seer")+(measurements!F2:F="master")>0),9,FALSE,11,FALSE,15,FALSE,13,FALSE),9^9,2,1,TRUE),"")
```

The inner sort orders measurements newest first, with run ID, attempt, and
publication time as tie breakers. SORTN mode 2 with the key column as its sort
column selects one record per repository/month. Keep the spill area A2:O empty
on `monthly`.

Before onboarding more repositories, verify in the live Sheet:

1. Two runs for the same repo/month result in two raw rows but one monthly row.
2. A second repo creates another monthly row and preserves the first repo.
3. A later month preserves the previous month; uploading an old record does not
   change a newer record for the same month.
4. Monthly counts match the app's test coverage report.

### JPSurv branch tracking

Apply the `monthly!A2` formula above before the first manual `dev` run. To
compare branches, create a `monthly_by_branch` tab with the same A1:O1 header
and paste the formula below into A2. It appends the branch to the
repository/month key for deduplication and returns the existing 15 columns.
Keep the spill area A2:O empty on this tab.

```text
=IFNA(LET(raw_rows,FILTER(measurements!A2:O,measurements!A2:A<>""),keyed_rows,HSTACK(raw_rows,ARRAYFORMULA(CHOOSECOLS(raw_rows,1)&"|"&CHOOSECOLS(raw_rows,6))),snapshots,SORTN(SORT(keyed_rows,9,FALSE,11,FALSE,15,FALSE,13,FALSE),9^9,2,16,TRUE),ARRAY_CONSTRAIN(snapshots,ROWS(snapshots),15)),"")
```

Use `monthly_by_branch` as the Data Studio source for branch comparisons and
include `branch` as a chart dimension or filter. Keep the repository, project,
and program totals on `monthly` so each repository contributes once per month.

## 2. Set up Google WIF and the calling repo

Set the required **Actions variables** in each calling repo, or share organization
variables with participating repos. For repository variables, use
**Settings → Secrets and variables → Actions → Variables**:

- `COVERAGE_SHEET_ID`: the ID between `/d/` and `/edit` in the spreadsheet URL.
  Setting this enables publishing; leave unset until the Sheet/auth setup is ready.
- `COVERAGE_SERVICE_ACCOUNT`: service account email, such as
  `coverage-publisher@your-cloud-project.iam.gserviceaccount.com`.
- `COVERAGE_WIF_PROVIDER`: the full workload identity provider resource name,
  such as `projects/123456789012/locations/global/workloadIdentityPools/github/providers/github`.
  Use the Google Cloud **project number**, followed by your pool ID and provider ID.

Enable the IAM Service Account Credentials API and grant the CBIIT repository
identities `roles/iam.workloadIdentityUser` on the Sheets service account. For
organization-wide onboarding, map `attribute.repository_owner_id` to
`assertion.repository_owner_id` and use this IAM principal on the service
account, substituting the project number and pool ID from the provider resource.

```text
principalSet://iam.googleapis.com/projects/PROJECT_NUMBER/locations/global/workloadIdentityPools/POOL_ID/attribute.repository_owner_id/6399111
```

The service account needs Editor access to the Sheet. The shared job requests a
short-lived Sheets OAuth token using WIF.

For a provider dedicated to this publisher, restrict Google Cloud token exchange
to the calling organization, allowed refs and events, and the reusable workflow
identity. This example is for callers using `@main`, default branches named
`main` or `master`, and manual JPSurv runs on `dev`.

```text
assertion.repository_owner_id == '6399111' &&
assertion.event_name in ['push', 'workflow_dispatch'] &&
(assertion.ref in ['refs/heads/master', 'refs/heads/main'] ||
 (assertion.repository == 'CBIIT/nci-webtools-dccps-seer' &&
  assertion.event_name == 'workflow_dispatch' &&
  assertion.ref == 'refs/heads/dev')) &&
has(assertion.job_workflow_ref) &&
assertion.job_workflow_ref == 'CBIIT/nci-webtools-github-actions/.github/workflows/publish-coverage.yml@refs/heads/main'
```

Add allowed refs for repositories with other default branch names. For a
SHA-pinned caller, match the `job_workflow_ref` it sends or allow the approved
`job_workflow_sha` while also checking the workflow path.
Protect `main` when using it as the shared workflow reference and protect
JPSurv's `dev` branch when it can publish to the dashboard.

Land the shared workflow first. Migrate the app callers and verify a default-branch
run appends a row before requiring the reusable workflow claim on the existing
provider. That claim requirement would block any app still publishing directly.
A public caller such as JPSurv requires a public host repo. The GitHub job guard
and Google provider condition restrict who can publish.

See [GitHub's OIDC claims for reusable workflows](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/oidc-with-reusable-workflows)
and [Google's WIF setup](https://docs.cloud.google.com/iam/docs/workload-identity-federation-with-deployment-pipelines).

## 3. Connect Data Studio

Use the standard Google Sheets connector, select this spreadsheet and the
**monthly** worksheet, and enable the first row as field names. Keep the Sheet
and report private; GitHub SSO does not govern access to the exported metrics.
Choose report/data-source credentials and viewer permissions deliberately.

- Treat `covered_lines` and `total_lines` as numbers with SUM aggregation.
- Parse the text `month` into a Date field with `PARSE_DATE("%Y-%m-%d", month)`.
- Define coverage as `SUM(covered_lines) / SUM(total_lines)`; format as a percent.
  Do not average repository percentages for project/program totals.
- For current status, filter to one reporting month. Default to the desired
  current/latest month explicitly; summing multiple months is not current coverage.
- Use month on trend charts and program/project/repository as filters.
- Count distinct repositories within the selected month.
- For below-80% count, count distinct repositories conditionally where
  `covered_lines / total_lines < 0.80`, at repository/month grain.
- Display period differences as percentage points (85% minus 80% is +5 pp),
  not relative percent changes. Compare adjacent months at the same grouping.
- Display measurement time separately from publication time so stale data is visible.

Monthly totals include only repositories measured that month. If carry-forward
becomes necessary, add it explicitly while preserving measurement timestamps
and marking carried-forward rows; do not silently imply complete program coverage.

## Reusing this in another application

Expose the executable-line counts and the measurement time as job outputs. Pass
integer counts as strings and an ISO 8601 timestamp with a timezone, for example
`2026-12-16T15:30:00Z`. Call the shared workflow as a job after successful tests:

```yaml
  publish-dashboard:
    needs: coverage
    if: >-
      ${{ needs.coverage.result == 'success' && needs.coverage.outputs.measured-at != '' &&
          vars.COVERAGE_SHEET_ID != '' &&
          (github.event_name == 'push' || github.event_name == 'workflow_dispatch') &&
          github.ref == format('refs/heads/{0}', github.event.repository.default_branch) }}
    permissions:
      contents: read
      id-token: write
    uses: CBIIT/nci-webtools-github-actions/.github/workflows/publish-coverage.yml@main
    with:
      covered-lines: ${{ needs.coverage.outputs.covered-lines }}
      total-lines: ${{ needs.coverage.outputs.total-lines }}
      measured-at: ${{ needs.coverage.outputs.measured-at }}
      program: DCCPS
      project: Example app
```

Replace the labels with the dashboard program and project for the app. The schema
supports one coverage scope per repository. Multiple suites in one repository
should produce a single combined line report before calling the workflow.

Trigger a run on the app's default branch and compare the new `measurements`
row with its native test report. For JPSurv, also verify that a manual `dev` run
creates a `dev` row in `monthly_by_branch` and that `monthly` still shows the
`master` measurement for the same month.

Local publisher checks (no Google credentials required):

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s .github/scripts -p 'test_*.py' -v
```

References: [Google authentication action](https://github.com/google-github-actions/auth),
[Sheets append API](https://developers.google.com/workspace/sheets/api/reference/rest/v4/spreadsheets.values/append),
[SORTN](https://support.google.com/docs/answer/7354624),
[Google Sheets connector](https://docs.cloud.google.com/data-studio/connect-to-google-sheets).
