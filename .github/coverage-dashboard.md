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
`CBIIT/nci-webtools-dccps-seer` and `CBIIT/nci-webtools-dceg-risk-assessment`. The job checks out the shared repo at the same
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

## 1. Create the private Sheet

Enable the Google Sheets API in your Google Cloud project. Create a service
account and share the spreadsheet with its email as **Editor**. Use a dedicated
metrics spreadsheet because Sheets OAuth scope applies at spreadsheet level.

### First-upload registration

Each successful upload appends a raw row. The `repositories` formula creates one
entry per repository, even when two runs append concurrently. It uses labels from
the most recently measured run, the latest recorded GitHub default branch, and
the earliest reporting month. The branch tested and the default branch are
separate fields. Callers supply the same five workflow inputs as before.

Paste this header in `measurements!A1` (US Sheet locale).

```text
record_key	month	program	project	repository	branch	covered_lines	total_lines	measured_at	commit_sha	run_id	run_url	published_at	is_carried_forward	run_attempt	default_branch
```

The publisher checks A1:P1 before appending. Column P must be named
`default_branch`. On a sheet with the original A:O header, add P1 once.
Existing measurement rows can have an empty P cell.

Use the same header in `repositories!A1:F1` and `repository_overrides!A1:F1`.

```text
repository	program	project	reporting_branch	tracking_start_month	retirement_month
```

Keep at most one override row per repository and fill only fields that need an
explicit value. Format E:F as dates and use the first of the month. The
retirement month is inclusive. To track a repo before its first upload, enter
its labels, reporting branch, and tracking start here. Preserve JPSurv's
historical reporting branch with `CBIIT/nci-webtools-dccps-seer` in column A and
`master` in D. Move existing manual exceptions here before installing the
formula. Keep the spill area in `repositories!A2:F` clear.

In `repositories!A2`, enter:

```text
=LET(raw,measurements!A2:P,overrides,repository_overrides!A2:F,hist,IFNA(SORT(FILTER(raw,CHOOSECOLS(raw,5)<>""),9,FALSE,11,FALSE,15,FALSE,13,FALSE),MAKEARRAY(1,16,LAMBDA(i,j,""))),keys,VSTACK(CHOOSECOLS(hist,5),CHOOSECOLS(overrides,1)),IFNA(LET(repos,SORT(UNIQUE(FILTER(keys,keys<>""))),MAKEARRAY(ROWS(repos),6,LAMBDA(i,j,LET(repo,INDEX(repos,i),custom,IFNA(INDEX(FILTER(CHOOSECOLS(overrides,j),CHOOSECOLS(overrides,1)=repo,CHOOSECOLS(overrides,j)<>""),1),""),rows_for_repo,IFNA(FILTER(hist,CHOOSECOLS(hist,5)=repo),MAKEARRAY(1,16,LAMBDA(r,c,""))),first_month,INDEX(rows_for_repo,ROWS(rows_for_repo),2),IF(custom<>"",custom,SWITCH(j,1,repo,2,INDEX(rows_for_repo,1,3),3,INDEX(rows_for_repo,1,4),4,IFNA(INDEX(FILTER(CHOOSECOLS(rows_for_repo,16),CHOOSECOLS(rows_for_repo,16)<>""),1),INDEX(rows_for_repo,1,6)),5,IF(first_month="","",IF(ISNUMBER(first_month),first_month,DATEVALUE(first_month))),6,"")))))),""))
```

### JPSurv branch tracking

Copy the first 15 measurement headers to `monthly_by_branch` and `monthly`.
In `monthly_by_branch!A2`, select the newest run per repository, branch, and
Eastern reporting month.

```text
=IFNA(LET(raw_rows,FILTER(measurements!A2:O,measurements!A2:A<>""),keyed_rows,HSTACK(raw_rows,ARRAYFORMULA(CHOOSECOLS(raw_rows,1)&"|"&CHOOSECOLS(raw_rows,6))),snapshots,SORTN(SORT(keyed_rows,9,FALSE,11,FALSE,15,FALSE,13,FALSE),9^9,2,16,TRUE),ARRAY_CONSTRAIN(snapshots,ROWS(snapshots),15)),"")
```

In `monthly!A2`, select each registered repository's official reporting branch.

```text
=IFNA(FILTER(monthly_by_branch!A2:O,monthly_by_branch!E2:E<>"",monthly_by_branch!F2:F=ARRAYFORMULA(IFNA(VLOOKUP(monthly_by_branch!E2:E,repositories!A2:D,4,FALSE),""))),"")
```

Use `monthly_by_branch` as the Data Studio source for branch comparisons and
include `branch` as a chart dimension or filter. Keep the repository, project,
and program totals on the official branch views so each repository contributes once per month.

## 2. Set up Google WIF and the calling repo

Set the required **Actions variables** in each calling repo, or share organization
variables with participating repos. GitHub resolves `vars` in the calling repo.
Setting variables only in the shared workflow repo does not configure app runs.
For repository variables, use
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
`main` or `master`, and manual JPSurv and Risk Assessment Tools runs on `dev`.

```text
assertion.repository_owner_id == '6399111' &&
assertion.event_name in ['push', 'workflow_dispatch'] &&
(assertion.ref in ['refs/heads/master', 'refs/heads/main'] ||
 (assertion.repository in ['CBIIT/nci-webtools-dccps-seer', 'CBIIT/nci-webtools-dceg-risk-assessment'] &&
  assertion.event_name == 'workflow_dispatch' &&
  assertion.ref == 'refs/heads/dev')) &&
has(assertion.job_workflow_ref) &&
assertion.job_workflow_ref == 'CBIIT/nci-webtools-github-actions/.github/workflows/publish-coverage.yml@refs/heads/main'
```

Add allowed refs for repositories with other default branch names. For a
SHA-pinned caller, match the `job_workflow_ref` it sends or allow the approved
`job_workflow_sha` while also checking the workflow path.
Protect `main` when using it as the shared workflow reference and protect
the `dev` branch of JPSurv and of Risk Assessment Tools when it can publish to the dashboard.

Land the shared workflow first. Migrate the app callers and verify a default-branch
run appends a row before requiring the reusable workflow claim on the existing
provider. That claim requirement would block any app still publishing directly.
A public caller such as JPSurv requires a public host repo. The GitHub job guard
and Google provider condition restrict who can publish.

See [GitHub's OIDC claims for reusable workflows](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/oidc-with-reusable-workflows)
and [Google's WIF setup](https://docs.cloud.google.com/iam/docs/workload-identity-federation-with-deployment-pipelines).

## 3. Connect Data Studio

Use the standard Google Sheets connector, select this spreadsheet and the
**monthly_filled** worksheet for last-known trends (or **monthly** for measured months), and enable the first row as field names. Keep the Sheet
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

The live workbook's `monthly_filled` tab uses the registry's tracking dates and
official measurements. It retains line counts and the source measurement time
in months marked **Carried forward**. **Never measured** rows have blank counts.
Use `measurement_status` to report freshness alongside weighted coverage.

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
row with its native test report. Check column P against the GitHub default branch and verify that `repositories` contains one entry for the app. For JPSurv, also verify that a manual `dev` run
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
