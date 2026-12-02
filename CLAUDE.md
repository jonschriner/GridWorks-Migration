# Smartsheet Sunset Migration — project context

Handoff from a Claude.ai planning conversation (Oct–Nov 2026). Read this first.

## Goal
Smartsheet is being retired in ~12 months (decided Oct 2026). Move all active
sheets, data, attachments, and automations for HDR Document Control & Engineering
Workspaces to Microsoft 365, and archive everything else read-only.

## Plan-wide baseline (Nov 20, 2026)
The first inventory used `GET /sheets`, which only lists sheets the token's user
can access, even for a System Admin. It found **891 sheets**. The Admin Center
Sheet Access report, deduplicated by asset type and Item ID, matches Plan Usage:
**5,670 sheets, 4,799 reports, and 1,309 dashboards**. Plan Usage lists
**1,092 workspaces**; the export references 979 unique workspace IDs and is
not a workspace inventory.

| Modified on or after (UTC) | Sheets modified | Sheets last modified before cutoff |
| --- | ---: | ---: |
| 2025-11-20 (12 months) | 2,413 (42.6%) | 3,257 (57.4%) |
| 2024-11-20 (24 months) | 3,834 (67.6%) | 1,836 (32.4%) |

These are modification counts, not migration or archive decisions. Older
sheets can still be in use. The profiling findings below apply only to the
891-sheet subset.

## Key findings (891-sheet scope)
- 727 template sheets = ~122 active projects; 164 standalone sheets.
- Template tab counts: DEP Schedule 72, DEC Schedule 48, Action Items 123,
  RFI Tracker 123, Issues/Risks 124, Notes/Attachments 83, Change Log 11,
  Workshare Agreements 17, Lessons Learned 4, 99-Metrics 122 (= 727).
- Schemas are nearly uniform. Schedules have 8 variants -> 18-column superset.
  Notes has 3 older variants; Action Items has 1 (adds Project Name).
- All 120 schedule sheets use predecessors -> Planner Premium, not SharePoint lists.
  Unreconciled: 2 "DMW Schedule", 1 "01 - Schedule", 2 DEC templates.
- 122 metrics sheets are identical (6 cols) -> rebuilt once as Power BI measures; not loaded.
- Drawing Management Queue's 70 automation rules = ~10 request types x 4 OpCos +
  deadline reminders -> ~3-4 flows driven by a routing table (data, not branches).
  Other complex sheets (Doc Control Queue, FM Matrices, QC Review) not yet analyzed.
- Extended report: 31 published sheets (public/editable links + iCal break at cutover);
  194 with summary fields (-> central project register); 178 with row hierarchy;
  131 with hierarchy formulas (~123 are schedule roll-ups that Planner does natively;
  ~8 need redesign); 454 with contact columns (audit external domains);
  6 with update requests. "0 forms" and "0 conditional formatting" are likely API
  blind spots, not facts - verify in the Smartsheet UI.
- ~7.5 GB attachments (QC Submittal Archives alone ~4 GB). Likely higher plan-wide.
- Active standalone sheets not yet assigned: PPE inventory/transactions, grants,
  Team PTO & Travel, JLL/CRE, transmittal/QC rollups, yearly Archive Queues.
  HR-like sheets (Current Team Members, Offboarding) need restricted handling.

## Target architecture (Microsoft 365)
- Per project: one SharePoint site provisioned **as code** from one template
  (PnP / site templates): 7 lists (Action Items, RFI, Issues/Risks,
  Notes/Attachments, Change Log, Workshare, Lessons Learned) + a document library
  + a link to the project's Planner Premium plan. Open: give every site all 7
  lists, or only those the project used?
- Schedules and project/CA trackers -> Planner Premium (Project Online retired
  Sept 30 2026). FluentPro Project Migrator is the candidate bulk tool.
- Summary fields -> one central project register list (also the Project ID master).
- Add a Project ID column to every list.
- One Power BI report: per-project view + all-project roll-up.
- Automations -> Power Automate. Complex tier: SharePoint vs Dataverse + Power Apps,
  decided at the pilot gate.
- Attachments -> document libraries linked to list items (not list-item attachments).
- Everything (JSON, Excel, files, comments, history, manifest) -> read-only archive.

## Plan
- Phase 0 (now): full archive + attachment staging with file-to-row manifest.
- Phase 1 (months 1-2): pilot 2-3 projects; formula, rule, and link audits;
  go/no-go gate re-baselines estimates.
- Phase 2 (months 3-6): Workstream A (project workspaces) and B (standalone).
- Phase 3 (months 3-10): Workstream C (complex workflows) - critical path.
- Phase 4 (months 9-11): validation, training, cutover comms. Month 12: decommission.

## Open decisions
1. Platform, licensing (Power BI, premium connectors), external user access.
2. Owners for complex workflows and newly found active sheets.
3. 122 workspaces vs one set of lists with Project ID.
4. Which 2-3 pilot projects (typical, attachment-heavy, schema variants).
5. Priority order: active projects first, or archive old first.
6. Start staging + archive now (recommended: yes).

## Files
- `scripts/smartsheet_explore.py` - per-sheet profiler (read-only). Provides
  `profile_sheet()`, used by the org script.
- `scripts/smartsheet_org_inventory.py` - plan-wide inventory (System Admin):
  `count` (org-wide list via GET /users/sheets + modifiedSince activity split),
  `discover` (Assume-User per user -> sheets/reports/dashboards, reconcile),
  `profile` (resumable, impersonating an accessible user). Profiling and its
  summary are restricted to sheet IDs in `org_inventory/org_sheets.csv`.
  `count` does not use Assume-User. If it fails, check the Smartsheet HTTP status
  and error code before treating it as a System Admin permissions issue.
- `deck/Smartsheet_Sunset_Migration_Assessment.pptx` - 15-slide team deck. Its
  generator source was not preserved; edit the .pptx directly.
- The user's own extended-report profiler is NOT in this folder.

## Next steps
1. Get security/IT sign-off for Assume-User impersonation.
2. Complete: plan-wide counts and modification windows from the Sheet Access
   report. `org_inventory/org_sheets.csv` is the reconciliation baseline;
   the export did not include creation timestamps.
3. Discovery scanned 359 users with no reported errors and found 5,165 of
   5,670 baseline sheets. It also found 4,942 sheets outside the baseline;
   those are excluded from profiling. Rerun `... profile --limit 5` for five
   new in-plan profiles before a full run. Investigate the 505 missing
   baseline sheets separately, starting with the 112 modified within 12 months.
4. Add the Assume-User header to the user's extended profiler, using
   `access_user` from `discovered_assets.csv`.
5. Update deck figures and the migrate-vs-archive split from real numbers.
6. Run the DMQ-style rule analysis on the other complex sheets.

## Rules for working in this repo
- Smartsheet scripts must stay **read-only (GET only)**.
- Never commit tokens; use the `SMARTSHEET_TOKEN` environment variable.
- Inventory outputs and the Sheet Access ZIP contain sensitive asset names;
  the ZIP also contains sharing details. Keep both in restricted storage and
  out of version control.
- Respect Smartsheet's ~300 requests/min limit (scripts throttle to ~270).
