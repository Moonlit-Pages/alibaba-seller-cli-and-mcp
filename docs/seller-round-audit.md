# Offline seller round audit

Run from the repository root with Node 22 or later. Supply one sanitized UTF-8
JSON object on stdin (maximum 4 MiB). The command takes no arguments and never
runs a check, logs in, retries, or reads account files.

```sh
node scripts/seller-round-audit.mjs <<'JSON'
{
  "expectedSlots": ["s1", "s2", "s3", "s4"],
  "results": [
    {"slot":"s1","auth_reason":null,"session":"valid","durationMs":0,"periodUniqueVisitors":4,"dailyVisitorSum":7},
    {"slot":"s2","session":"expired","durationMs":120},
    {"slot":"s3","priorRejectionSkipped":true}
  ]
}
JSON
```

Assign each seller a distinct round-local slot (`s` followed by 1–9 digits,
no leading zero). Include the full planned roster even for a partial sweep.
Only copy the fields below. Never pipe raw CLI output, account names, paths,
credentials or diagnostics. Extra fields are ignored.

- Copy `auth_reason` from `auth check`. An explicit JSON null means ready.
  Omit the key for an unmeasured check. Readiness alone leaves the session unknown.
- Copy `session` from `session status`. Set the optional boolean
  `priorRejectionSkipped` only to record an operator skip after prior rejection.
- Use nonnegative safe integers for optional measurements. Omit or use null
  for unavailable values. Zero is measured.

Each slot contributes once. Repeated rows can supply complementary fields.
Conflicting non-null values, unlisted slots, malformed input and invalid
measurement types fail with exit 1, empty stdout and a fixed stderr message.
Success prints one aggregate JSON object and exits 0, even for security stops.

## Reading the summary

Coverage counts distinct expected and reported slots, the unreported gap and
slots with a session string. The example reports three of four slots and two
session results. The auth check has its own reported and ready counts.

The first matching outcome wins.

| Evidence | Outcome |
| --- | --- |
| `auth_reason=challenge_required` | securityStop |
| `wrong_account` in either field | wrongAccount |
| `priorRejectionSkipped=true` | priorRejectionSkipped |
| `session=expired` or `auth_reason=session_expired` | expiredOrChallenge |
| `session=none`, `auth_reason=no_browser_session` or no row | missing |
| `session=valid` | valid |
| Anything else, including an unrecognized session | unknown |

For valid slots only, supply directly measured `periodUniqueVisitors` and/or
`dailyVisitorSum` for the same complete period. The latter sums daily unique
counts and is only an upper bound because visitors can return. After merging
rows for each slot, the audit requires `dailyVisitorSum >= periodUniqueVisitors`
when both are measured. A violation exits 1 with empty stdout and only
`Invalid round input` on stderr. The audit never compares different slots.

Weekly sums are ignored. Each metric reports its own measured slot count and sum. The sum of
slot-level uniques can count the same visitor across sellers.

`durationMs` is elapsed time per slot across all outcomes. The summary reports
sample count and nearest-rank p50 and p95 in milliseconds. Empty samples yield
null percentiles and unmeasured visitor totals are null. Nothing is extrapolated.
