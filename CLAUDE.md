# GolfReelz — working notes

## Git

**Work directly on `main`. Do not create feature branches.** Commit and
push to `origin/main`. Render deploys `origin/main` automatically, so a
push IS the deploy and work parked on a side branch never reaches the
app at all.

There is no Replit sync and has not been for a while. An earlier
version of this file said the owner synced from Replit's Git panel;
that was the stated reason for the rule above and it is no longer
true. The rule itself is unchanged — only now it is Render reading the
branch rather than a person.

## What a push does and does not reach

**`backend/` and `frontend/` ship on the push.** Nothing else to do.

**`pi-agent/` does not.** That code runs on the two Raspberry Pis at
the course, and it only changes when somebody runs
`sudo /opt/golfreelz-agent/update.sh` on each rig. A fix to detection,
triggering, the keep-alive, the segment ring or anything else under
`pi-agent/` is not live just because it is pushed — say so when
handing one over, because the two halves of this repo deploy by
completely different routes and the difference is invisible from the
commit.
