# cron watchdog incident — stale watchdog copy killed engines 65x in one night

Date: 2026-12-18, 00:57-12:00 UTC. Found during the post-rollout soak of
release db9e4db: the main paper engine restarted 44+ times in eleven hours
after running 56 hours uninterrupted before the rollout.

## What happened

The main engine process exited cleanly every ~9-10 minutes, all night:
65 `shutdown requested` exits, exit code 0, zero `watchdog-ordered`
shutdowns, zero feed-watchdog state increments. Every restart re-seeded,
re-armed the GOLD position, ran for ten minutes, and died before the first
hourly close — so no bot on the main book processed a single live bar all
night. The desk never traded badly: entries were frozen, the re-arm chain
is idempotent, and the kill itself was a clean stop. But the book was
blind.

## The mechanism

Two installations of `pi-feed-watchdog.sh` existed side by side:

- the new systemd timer (`hedgefund-feed-watchdog.timer`, installed with
  db9e4db) running the release-pinned script — the version WITH boot
  protection: a freshly restarted engine is legitimately "stale" until its
  first close, so the verdict only forms after the boot grace of one
  staleness timeout (90 minutes for 1h bars);
- a stale **crontab** entry (`*/5 * * * *`), a leftover from the
  pre-systemd era, running the OLD script out of the unmaintained
  `~/HedgeFund` checkout. That version (visible at commit 4cd086a) has no
  boot protection at all: it reads `feed_stale` — true for ANY bot that
  has not yet received its first close — and kills the main pid after two
  consecutive checks.

The arithmetic is exact: a fresh boot is stale on check one (~minute 5)
and stale again on check two (~minute 10), so the kill lands at minute
~10 of every engine's life. For 1h bars the first close can legitimately
be 60 minutes away. Any restarted engine was therefore guaranteed dead
before its first bar — a kill switch on restarts themselves. It never
fired before the rollout only because the pre-rollout engine had 56h of
uptime and bars flowing.

Compounding context: the Pi's network degraded 00:10-04:00 UTC the same
night (undervoltage-era hardware, separate story), so tapes were genuinely
starving and every restart re-entered the same dead tape — but the network
was not the killer. The cron copy was: within minutes of commenting it
out, engines survived past the ten-minute mark for the first time all
night, and have been stable since.

## What the evidence looked like

The detection path matters because the killer was invisible in every
obvious place:

- exit code 0 and `shutdown requested` — a SIGTERM, not a crash and not
  the in-process watchdog (which logs `watchdog-ordered shutdown` and
  exits 3);
- the NEW watchdog was provably innocent: state file all zeros, journal
  empty — because its boot grace never elapsed in a 10-minute life;
- restart times spaced ~10 minutes apart, not clock-aligned — a
  boot-relative killer, not a scheduled one;
- the old script writes its state and log under `/tmp` — volatile, gone
  by the time anyone looks — which is exactly why a kill switch can
  operate for hours leaving no trace in any persistent location.

## What was fixed

- Both stale crontab lines (feed-watchdog, and the validate-grid duplicate
  found beside it) commented out with provenance. The systemd timers are
  now the sole owners of both jobs.
- Engines verified stable for hours afterwards; the GOLD re-arm chain
  completed at the first clean close (12:00 UTC) with both protective
  orders accepted.

## Lessons that outlive the incident

1. **Installing a systemd replacement never removes the cron original.**
   Every cron-to-timer migration needs the removal of the old entry as part
   of the same change — otherwise the two installations diverge silently,
   and the stale one keeps last year's semantics forever. Anything in the
   user crontab that duplicates a systemd timer is a regression waiting
   for a restart.
2. **A watchdog without boot protection is a kill switch on restarts.**
   The boot grace is not a refinement; it is the difference between the
   watchdog and the disease. Any future watchdog design review should
   treat "what does this do to a process in its first interval" as the
   first question.
3. **Volatile forensic state hides crimes.** State and logs for anything
   that can kill a process belong in persistent storage
   (`~/.local/state/hedgefund/`), never `/tmp` — the new script already
   does this; the lesson is why it matters.
4. The empirical proof pattern — remove the suspect, watch the symptom
   stop within minutes — closed the case faster than any amount of log
   archaeology. When a system dies on a period, the cheapest experiment
   is disabling the periodic suspect.
