# Step counts (opt-in)

The Linux, Mac and Windows apps can count the steps that people reach, to show
where they stop. It is off until the person says yes.

## What is sent

One request for each step, at most once for each run of the app:

```
GET https://bootables.goatcounter.com/count?p=funnel/<name>&e=true
User-Agent: Escape Hatch/app
```

The request has no other parameter, no cookie, no referrer and no identifier of its own.
It has no app or system version, no language, no system name, no error text,
and no file names or contents. As with any request, the server sees the IP
address that it comes from, and the consent question and the switch say so.

The counts go to GoatCounter, the account that bootables.org also counts into.
The names start with `app_` to keep them apart from the website's.

| Name | When |
|---|---|
| `app_open` | The app starts, with counting already on |
| `app_image_chosen` | A system is picked, for a USB stick or to move this computer |
| `app_download_started` | The download for a USB installer starts |
| `app_download_finished` | That download ends well and the next stage starts. A failed download is not counted |
| `app_preflight_pass` | The check of this computer lets the move go on. On a Mac: the check page. On Windows: the install check grants the plan |
| `app_preflight_fail` | The check refuses, finds the system unfit, or cannot finish |
| `app_keep_chosen` | The move is confirmed and keeps the old system. Every move of the Linux and Mac apps does; on Windows, "Switch now, keep" does |
| `app_move_finished` | The move ends well, before the restart. On a Mac: the install ends and the recovery steps start |
| `app_move_failed` | The move fails |

Not counted: "Try first" and "replace the old system", which the Linux and Mac
apps do not offer. The Windows app offers them, and it does not count "Try first" or
"Replace Windows": a move with "Replace Windows" is not counted as `app_keep_chosen`.
The first start of the new system and "go back" happen outside this run of the
app, so no app counts them.

The counts are a sample of the people who said yes. They are not linked
visits: nothing connects one step to another.

A failed request is dropped. Nothing is queued or sent again. Nothing from
before the "yes" is sent later.

## Turn it off

The app asks once, at the first start. Closing the question means no. The
switch **Share step counts** on the start page changes the answer at any time.
Only the answer is stored. On Linux it is in `tunaos-media-writer/funnel` under
`XDG_CONFIG_HOME`. On a Mac it is the preference `shareStepCounts` of the app.
On Windows it is the file `funnel` in `%LocalAppData%\Escape Hatch`, with only
`yes` or `no`. A file that cannot be read, or holds anything else, means no.
If the Windows app cannot store a switch to off, it stops counting at once and
says so, because the old `yes` could start counting again at the next start.
Tests, the drive mode (`WOOTC_E2E_DRIVE=1`) of the Windows app and the
`--fake-helper` test mode of the Mac app never count.
