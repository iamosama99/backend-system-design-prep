# 11.30 Google Calendar

## Quick Reference

| | |
|---|---|
| Core problem | Store events for hundreds of millions of users, including recurring events that never end, show any date range in the viewer's time zone, find free time across many people's calendars, and fire billions of reminders on time |
| Recurring events | Store the **rule** (RFC 5545 RRULE) on one series row plus **exceptions** (moved or cancelled instances). **Expand on read** for the requested window; optionally keep a bounded, derived index (next 12 months) for free/busy and reminders. Never materialise every occurrence forever |
| Time | Store **local wall time + IANA time zone** (`09:00 America/New_York`) as the truth, with a derived UTC instant for indexing. Expand recurrences in local time, so a 9:00 meeting stays at 9:00 across DST. All-day events are dates, not instants |
| Sharing | Calendars have ACLs (owner, writer, reader, free/busy only); event visibility can hide details. Checks run on every read in the calendar service (9.2) |
| Free/busy | A per-user busy-interval index (from single events and expanded recurrences), merged across attendees with a sweep line to find common free slots within working hours |
| Reminders | Computed fire times go into a **time-bucketed reminder index** (5.17); dispatchers read only the current minute's bucket. Recurring events schedule only the next occurrence's reminder |
| Biggest traps | Expanding recurring events into rows forever; storing local times without a time zone; finding due reminders by scanning every event |

## What's Being Tested

A calendar is mostly about modelling, and the interviewer uses it to see whether you get the hard parts of time right:

- **Data modeling from access patterns** (6.1): range queries over a user's calendars, free/busy across users, reminders due now, incremental sync. The schema follows from those.
- **Recurring events:** the rule-plus-exceptions model, expansion on read, edits to one instance or to "this and following", and why materialising every occurrence is a trap.
- **Time zones and daylight saving:** what to store, what to derive, and how a recurring meeting behaves when clocks change or a country changes its rules.
- **Authorization** (9.2): shared calendars, free/busy-only access, private events, invitations.
- **Scheduling at scale** (5.17): billions of reminders a day, spiky around the hour, without scanning all events.

## Try It First

Attempt this in 45 minutes before reading on: design a calendar service for 200 million users. Users create one-off and recurring events (some with no end date) in their own time zones, invite others, share calendars, and get reminders before events. A "find a time" feature shows when ten colleagues in three time zones are all free next week. Users view their calendar by day, week or month on web and mobile.

## Requirements

### Functional

- Create, edit and delete events: one-off, all-day, multi-day and recurring (daily, weekly on certain days, monthly on the "second Tuesday", yearly), with or without an end.
- Edit or cancel one occurrence, or "this and all following".
- View any date range across the user's own and subscribed calendars, in the viewer's time zone.
- Invite attendees; attendees accept, decline or tentatively accept; organisers see responses.
- Share calendars with people or groups at different access levels; mark events private.
- Free/busy and "find a time" across multiple people.
- Reminders (notification or email) at chosen offsets before events.
- Sync to mobile and third-party clients.

### Non-functional

- 200 million users, 100 million daily active.
- Calendar views in under 200 ms; free/busy for 10 people over a week in under 500 ms.
- Reminders delivered within a minute of their time.
- Events never shift because of time zone handling bugs or DST.
- Highly available reads; writes strongly consistent for the organiser.

### Out of scope

- Video conferencing and room booking hardware.
- Email processing of invitations from other providers (iCalendar over email is supported as an import format).
- Tasks and to-do lists.

## Estimation

**Events.**

- 200M users × about 500 stored events each (a recurring series counts once) ≈ **100 billion event rows**, about 1 KB each with attendees and descriptions: **100 TB**.
- Writes: about 200M creates and edits a day ≈ **2,300/s**, peaking on weekday mornings.

**Reads.**

- 100M daily users × about 20 calendar views a day (opening the app, switching weeks) ≈ 2 billion range queries/day ≈ 23,000/s, about **70,000/s** at peak.
- Each view covers several calendars (own, team, holidays) and a window of 1 day to 6 weeks.

**Reminders.**

- About 5 reminders per active user per day: **500 million/day**, about 6,000/s on average.
- They're spiky: meetings start on the hour and half hour, and reminders are usually 10 or 30 minutes before, so the minutes at :50, :20 and :00 carry many times the average: **60,000/s** or more for a minute at a time.

**Materialising recurrences forever.** A daily stand-up with no end date is infinite. Even capped at 10 years, it's 3,650 rows, and an edit to the series ("move to 9:30") rewrites them all. Say 500 million recurring series, mostly weekly (520 rows in 10 years) with some daily: on average about 1,000 rows each, so eager expansion to 10 years is about **500 billion occurrence rows**, five times the 100 billion event rows themselves, rewritten on every series edit. A bounded 12-month derived index is a tenth of that, and is only an optimisation.

**Free/busy.** A week for 10 people: 10 busy lists of a few dozen intervals each. Small, if each user's busy intervals are readily available.

## Storage Schema

**Calendars:** `calendars(calendar_id, owner_id, name, default_time_zone, color, kind)` (primary, secondary, holidays, resource).

**ACL:** `calendar_acl(calendar_id, principal, role)`, where principal is a user, group or domain, and role is `owner`, `writer`, `reader` or `free_busy_reader`.

**Database choice.** Events, attendees and ACLs go in a horizontally sharded relational store with strong consistency per shard: Spanner (or sharded Postgres, such as Citus) keyed by `calendar_id`. The reasons: range queries over indexed time columns, transactions for series splits and attendee updates, and conditional writes for `If-Match`. The derived indexes (`busy_index`, `reminder_jobs`) are simple key-range lookups at high write rates, so they go in a wide-column store such as Bigtable or Cassandra.

**Events** (sharded by `calendar_id`):

| Column | Notes |
|---|---|
| `event_id`, `calendar_id`, `organizer_id` | |
| `title`, `description`, `location`, `visibility` (default, public, private), `transparency` (busy, free) | |
| `start_local`, `start_tz`, `end_local`, `end_tz` | wall time plus IANA zone; the source of truth for timed events |
| `start_date`, `end_date` | for all-day events (dates, no zone) |
| `start_utc`, `end_utc` | derived instants for indexing single events, and the first occurrence of a series (the series start) |
| `rrule` | e.g. `FREQ=WEEKLY;BYDAY=MO,WE;UNTIL=20271231T000000Z`, null for single events |
| `exdates` | cancelled occurrence start times (in the series' local time) |
| `series_end_utc` | derived end of the series (`+∞` if no end), for range queries |
| `series_id`, `original_start_local` | set on an **exception**: the series it modifies and which occurrence |
| `version`, `updated_at`, `deleted` | for optimistic concurrency and sync |

Indexes: `(calendar_id, start_utc)` for single events; `(calendar_id, start_utc, series_end_utc)` where `rrule` is not null, for series; `(series_id, original_start_local)` for exceptions.

**Attendees:** `attendees(event_id, attendee_id, response, is_optional)`, plus an **attendee event index** `attendee_calendar_events(attendee_calendar_id, event_id, start_utc, series_end_utc, response, personal_reminders, color)` so each attendee's range query stays on their own calendar's shard.

**Derived indexes:**

| Index | Contents | Rebuilt from |
|---|---|---|
| `busy_index` | per user per month: sorted busy intervals (UTC) for the next 12 months | events, attendee entries, expansions |
| `reminder_jobs` | `(fire_bucket_minute, shard)` → `(user_id, event_id, occurrence_start, offset, event_version)` | events and user reminder settings |
| `calendar_changes` | per calendar, an increasing change sequence for sync tokens | outbox events |

## High-Level Design

```mermaid
graph LR
  C[Web, mobile, CalDAV clients] --> API[Calendar API]
  API --> CS[Calendar service<br/>expand recurrences on read]
  CS --> ACL[ACL checks<br/>on every read]
  CS --> EDB[(Events + attendees<br/>sharded by calendar)]
  EDB -->|outbox| K[[Kafka: event changes]]
  K --> FAN[Invitation fan-out<br/>attendee calendar index]
  FAN --> EDB
  K --> BUSY[Busy index builder]
  BUSY --> BI[(Busy index<br/>12 months)]
  K --> REMS[Reminder scheduler]
  REMS --> RJ[(Reminder jobs<br/>by minute bucket)]
  RJ --> DISP[Reminder dispatchers] --> NOTIF[Notification service]
  K --> SYNC[(Change log<br/>sync tokens)]
  K --> SRCH[Search index]
  API --> FB[Free/busy service] --> BI
  TZ[tzdata updates] --> REC[Recompute derived UTC<br/>for affected zones]
  REC --> EDB
```

- **Reads:** the calendar service loads single events and series that overlap the requested window from the viewer's calendars, expands series in their own time zones, applies exceptions, filters by permission and returns occurrences in the viewer's zone.
- **Writes** go to the events store with an outbox event. Consumers update attendees' calendar indexes, the busy index, reminder jobs, the sync change log and search.
- **Reminders** are found by time bucket, never by scanning events.
- **Time zone database updates** trigger recomputation of derived UTC fields for future events in the affected zones.

## API Design

```
GET /v1/calendars/events?calendars=primary,team-eng&from=2026-12-21&to=2026-12-28&tz=Europe/Berlin
  200: { "occurrences": [ { "event_id": "e_1", "occurrence_start": "2026-12-21T09:00:00-05:00",
                            "start": "2026-12-21T15:00:00+01:00", "end": "...", "title": "Standup",
                            "recurring": true, "series_id": "e_1" } ] }

POST /v1/calendars/{cal}/events
  { "title": "Standup", "start": { "local": "2027-01-04T09:00", "tz": "America/New_York" },
    "end": { "local": "2027-01-04T09:15", "tz": "America/New_York" },
    "rrule": "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR", "attendees": ["u_2", "u_3"],
    "reminders": [ { "method": "push", "minutes": 10 } ] }

PATCH /v1/events/{id}?scope=this&occurrence=2027-01-11T09:00      (one instance -> exception row)
PATCH /v1/events/{id}?scope=following&occurrence=2027-02-01T09:00 (split the series)
  headers: If-Match: "v7"

POST /v1/events/{id}/responses { "response": "accepted" }

POST /v1/freebusy
  { "users": ["u_1", ...], "from": "2026-12-28T00:00Z", "to": "2027-01-02T00:00Z",
    "duration_min": 30, "working_hours": true }
  200: { "busy": { "u_1": [ ["...", "..."] ] }, "suggestions": [ "2026-12-29T15:00Z", ... ] }

GET /v1/calendars/{cal}/changes?sync_token=...   -> changed and deleted events since the token
```

- Event times are sent as **local time plus zone**, never as a bare local time or only as UTC.
- `If-Match` with the event version prevents two editors overwriting each other's changes (6.6).
- Occurrences returned to the client include the occurrence's original start, which identifies it in later edits.

## Detailed Design

### Recurring events

**The model.** A recurring event is one **series** row containing:

- The first occurrence's start and end (local time and zone).
- A **recurrence rule** (RRULE, from the iCalendar standard): `FREQ=WEEKLY;BYDAY=MO,WE;COUNT=20`, `FREQ=MONTHLY;BYDAY=2TU`, `FREQ=YEARLY;BYMONTH=3;BYMONTHDAY=3`. It can end with `UNTIL`, `COUNT`, or not at all.
- **EXDATEs:** occurrences that were cancelled.

Plus **exception** rows: an edited single occurrence ("this week's standup moves to 10:00") is a separate row with `series_id` and `original_start_local` identifying which occurrence it replaces, and its own times, title or attendees.

**Expanding on read.** To show a week:

1. Find single events whose `[start_utc, end_utc)` overlaps the window, and series whose `[start_utc, series_end_utc)` overlaps the window (with `+∞` for endless series).
2. For each series, generate its occurrences that fall in the window, **in the series' own time zone**.
3. Remove EXDATEs; replace occurrences that have exception rows with those rows (which may have moved into or out of the window, so exceptions are also found by their own times).
4. Merge with single events, filter by permissions, and convert to the viewer's zone.

```typescript
// Weekly expansion in local wall time (using the Temporal API; a library like Luxon works the same way).
export function expandWeekly(series: Series, windowStart: Temporal.Instant, windowEnd: Temporal.Instant): Occurrence[] {
  const zone = series.startTz;                                       // e.g. "America/New_York"
  const first = Temporal.PlainDateTime.from(series.startLocal);       // 2027-01-04T09:00
  const duration = Temporal.PlainDateTime.from(series.endLocal).since(first);
  const out: Occurrence[] = [];

  // Start from the week containing the window start (in the series' zone), not from the series' first week.
  let week = Temporal.PlainDate.from(windowStart.toZonedDateTimeISO(zone).toPlainDate())
    .subtract({ days: 7 });
  const until = series.untilUtc ?? windowEnd;

  for (; ; week = week.add({ days: 7 })) {
    for (const weekday of series.byDay) {                             // [1, 3] = Monday, Wednesday
      const date = week.add({ days: weekday - week.dayOfWeek });
      if (Temporal.PlainDate.compare(date, first.toPlainDate()) < 0) continue;
      const local = date.toPlainDateTime(first.toPlainTime());        // 09:00 local, whatever the UTC offset
      const start = local.toZonedDateTime(zone, { disambiguation: "compatible" }).toInstant();
      if (Temporal.Instant.compare(start, until) > 0 || Temporal.Instant.compare(start, windowEnd) >= 0) return out;
      if (series.exdates.has(local.toString())) continue;
      const end = local.add(duration).toZonedDateTime(zone, { disambiguation: "compatible" }).toInstant();
      if (Temporal.Instant.compare(end, windowStart) > 0) out.push({ seriesId: series.id, originalStartLocal: local, start, end });
    }
  }
}
```

(The sketch ignores `COUNT`, which requires counting occurrences from the series start; production code uses a full RRULE implementation that handles every rule part.)

Expansion is cheap: a few dozen occurrences per series per view, computed in microseconds. The cost of a calendar view is in finding the right rows, not in expanding them.

**Why not materialise every occurrence?**

- **Infinite series:** "every Monday, no end date" has no last row to write.
- **Edits multiply:** moving a daily stand-up from 9:00 to 9:30 rewrites every future row, thousands per series, and all their attendees' copies.
- **Time zone changes:** if a country changes its DST rules, every materialised UTC time in that zone may be wrong.
- **Storage:** hundreds of billions of occurrence rows across all users, rewritten on every series edit.

The rule is the truth; occurrences are computed. If some queries (free/busy, reminders) need occurrences ready-made, keep a **bounded, derived** expansion (the next 12 months), regenerated in the background as time advances and whenever the series changes. That's a cache, never the source.

**Editing.**

- **This occurrence:** create an exception row (or update it, if one exists). Deleting one occurrence adds an EXDATE.
- **This and following:** **split the series.** The original series gets `UNTIL` just before the chosen occurrence; a new series starts at that occurrence with the edited properties and the rest of the rule. Exceptions after the split point move to the new series (or are dropped if the change makes them meaningless, such as a time change).
- **All occurrences:** update the series row. Exceptions are kept if they still make sense (a moved instance stays moved) or reconciled with clear rules.
- Edits use the series' `version` for optimistic concurrency, so two people editing the same series don't silently overwrite each other.

### Time zones and daylight saving

**What can go wrong:**

- **Only a local time** (`2027-03-15 09:00`) is ambiguous: 9:00 where? A user who travels, or an attendee in another country, gets the wrong time.
- **Only a UTC instant** fixes the moment, but loses intent for recurring events. A weekly 9:00 New York meeting stored as "every 7 days from 14:00 UTC" becomes 10:00 New York after clocks go back in November, because New York moved from UTC−4 to UTC−5.
- **A fixed UTC offset** (`−05:00`) has the same problem: offsets change with DST.

**What to store:**

- **Timed events:** local wall time plus an **IANA zone name** (`America/New_York`, not "EST"). That's the user's intent: "9:00 in New York". The UTC instant is **derived** for indexing and stored alongside, but recomputable.
- **All-day events** are **dates** (`2027-03-03`), not instants. A birthday on 3 March is 3 March for everyone, not a 24-hour block starting at midnight in the creator's zone, which would span two days for viewers elsewhere.
- **Events spanning zones** (a flight from New York to London) have separate start and end zones.
- **Floating events** (rare: "take medicine at 8:00 wherever I am") are local time with no zone, explicitly marked.

**Recurrences across DST** are expanded in the series' zone, in local time: each occurrence is "Monday 9:00 New York", converted to an instant using the offset in effect on that date. So the meeting stays at 9:00 for New Yorkers, and moves by an hour for London attendees during the weeks when the US and UK change clocks on different dates. That's correct: the meeting really is at a different London time then.

**Edge cases at the transitions:**

- **Nonexistent times:** on the spring-forward day, 2:30 a.m. doesn't exist in New York. Policy: shift forward to 3:30 (the "compatible" rule in most libraries).
- **Ambiguous times:** on the fall-back day, 1:30 a.m. happens twice. Policy: take the earlier one.
- The policies must be consistent everywhere (server expansion, reminders, clients), so the same library rules are used in each.

**When the rules change.** Governments change DST rules, sometimes with only weeks of notice, and the IANA time zone database is updated. Because local time + zone is the truth, the fix is mechanical: when a new tzdata version is deployed, a job recomputes derived UTC fields (`start_utc`, series ranges, the busy index and reminder jobs) for **future** events in the affected zones. Past events keep the times they actually happened at. If only UTC had been stored, there would be no way to know which events were meant to be "9:00 local".

**Display.** The viewer's zone (from their settings or device) is used for rendering; attendees each see the event in their own zone. The server returns instants with offsets, and clients render them.

### Sharing, permissions and invitations

**Calendar ACLs (9.2):**

| Role | Can do |
|---|---|
| `owner` | everything, including sharing |
| `writer` | create and edit events |
| `reader` | see event details (except private events) |
| `free_busy_reader` | see only busy blocks, no titles or details |

- Principals can be users, groups or a whole domain ("everyone at the company can see my free/busy").
- **Every read is checked in the calendar service:** when a user views several calendars, each calendar's role decides whether occurrences are returned in full, as busy blocks, or not at all.
- **Private events** on a calendar shared with readers appear only as "busy" to anyone but the owner (and writers, depending on policy).
- Permission checks are cached briefly per (user, calendar), and invalidated when ACLs change.

**Invitations.** An event has one canonical copy owned by the organiser's calendar, with an attendee list. For each attendee on the platform, the fan-out worker writes an entry in `attendee_calendar_events` on the attendee's calendar shard, with the attendee's response, personal reminders and colour. That way:

- An attendee's range query reads only their own calendar's shard, not every organiser's.
- Responses (accept, decline) update the attendee entry and the canonical attendee list, and notify the organiser.
- Edits to the event by the organiser update the canonical row; the fan-out worker updates attendee entries (times, for indexing) and sends update notifications.
- **Large events** (an all-hands with 20,000 invitees) fan out asynchronously in batches. Inviting a group can store the group as one attendee and expand membership at read time for very large groups, trading read work for write work (10.4).
- **External attendees** (other providers) receive iCalendar invitations by email; their replies arrive the same way and update the attendee list.

### Free/busy and "find a time"

**The busy index.** For each user, a derived list of busy intervals in UTC for the next 12 months: single events and expanded occurrences from all their calendars, excluding events marked "free" (transparent) and invitations they declined. It's updated by the busy index builder whenever an event change reaches the user, and extended as time advances. Stored per user per month as a sorted array of intervals, so a week's query is one or two small reads.

**Answering a query** for 10 people over a week:

1. Check that the requester may see each person's free/busy (most organisations allow it within the domain).
2. Read each person's busy intervals for the window.
3. Merge all intervals into one sorted list of times when **anyone** is busy.
4. Walk the gaps between busy intervals and keep those at least as long as the meeting, intersected with everyone's **working hours** (each in their own zone) and excluding weekends and holidays where configured.
5. Rank candidates: earliest first, or prefer times that are mid-day in every attendee's zone.

```typescript
type Interval = [number, number];   // UTC epoch milliseconds, [start, end)

export function mergeBusy(lists: Interval[][]): Interval[] {
  const all = lists.flat().sort((a, b) => a[0] - b[0]);
  const merged: Interval[] = [];
  for (const [s, e] of all) {
    const last = merged[merged.length - 1];
    if (last && s <= last[1]) last[1] = Math.max(last[1], e);   // overlaps or touches: extend
    else merged.push([s, e]);
  }
  return merged;
}

export function findSlots(busy: Interval[], window: Interval, durationMs: number, allowed: Interval[]): Interval[] {
  const slots: Interval[] = [];
  let cursor = window[0];
  for (const [s, e] of [...busy, [window[1], window[1]] as Interval]) {
    if (s > cursor) {
      // free gap [cursor, s): intersect with everyone's working hours
      for (const [as, ae] of allowed) {
        const start = Math.max(cursor, as), end = Math.min(s, ae);
        if (end - start >= durationMs) slots.push([start, start + durationMs]);
      }
    }
    cursor = Math.max(cursor, e);
    if (cursor >= window[1]) break;
  }
  return slots;
}
```

`allowed` is the intersection of all attendees' working hours over the window, computed in each attendee's zone and converted to UTC.

Without the busy index, a free/busy query would load and expand every attendee's events across all their calendars for every query: workable for one person, slow for ten, and repeated constantly by scheduling assistants.

### Reminders

**The trap: scanning.** Finding due reminders by running "which events start in 10 minutes?" every minute across 100 billion events, with recurrence expansion, is a full scan of the largest table in the system, 1,440 times a day.

**A reminder index instead (5.17):**

- When an event is created or changed (or an attendee accepts with personal reminder settings), the reminder scheduler computes **fire times**: occurrence start minus each reminder offset, for each user who should be reminded.
- Each fire time is inserted into `reminder_jobs`, partitioned by **minute bucket** (`2026-12-22T09:50`) and spread over shards within the bucket, with the event's version.
- **Recurring events** get only the **next** occurrence's reminder. When it fires, the dispatcher schedules the following occurrence's reminder (rolling scheduling). An endless series never creates more than one pending job per reminder.
- **Dispatchers** each own some shards; every minute they read the current bucket's jobs for their shards (an index range read, not a scan), and hand them to the notification service (11.11) for push or email.

```typescript
export async function scheduleNextReminder(tx: Tx, ev: EventRecord, userId: string, offsetMin: number, after: Temporal.Instant) {
  const next = nextOccurrenceStart(ev, after);                       // expands the rule in its own zone
  if (!next) return;                                                 // series has ended
  const fireAt = next.subtract({ minutes: offsetMin });
  const bucket = fireAt.round({ smallestUnit: "minute", roundingMode: "floor" }).toString();
  await tx.exec(
    `INSERT INTO reminder_jobs (fire_bucket, shard, user_id, event_id, occurrence_start, offset_min, event_version)
     VALUES ($1, $2, $3, $4, $5, $6, $7) ON CONFLICT DO NOTHING`,
    [bucket, shardOf(userId), userId, ev.id, next.toString(), offsetMin, ev.version]);
}

export async function dispatchMinute(bucket: string, shard: number): Promise<void> {
  const jobs = await reminderJobs.read(bucket, shard);
  const byId = await events.getMany([...new Set(jobs.map(j => j.event_id))]);   // one batched read per shard, not one per job
  for (const job of jobs) {
    const ev = byId.get(job.event_id);
    if (!ev || ev.deleted || ev.version !== job.event_version) continue;   // stale job: the event changed
    if (!(await stillAttending(job.user_id, ev))) continue;               // declined or removed
    await notifications.send({ key: `${job.event_id}:${job.occurrence_start}:${job.offset_min}:${job.user_id}`,
                               userId: job.user_id, eventId: ev.id, occurrenceStart: job.occurrence_start });
    if (ev.rrule) await db.tx(tx => scheduleNextReminder(tx, ev, job.user_id, job.offset_min,
                                                         Temporal.Instant.from(job.occurrence_start)));
  }
}
```

**Handling change.** When an event moves, the scheduler writes new jobs with the new version; old jobs are left in place and skipped at dispatch because their version is stale (or deleted directly if cheap). That avoids having to find and remove jobs on every edit.

**Spikes.** The buckets for :50, :20 and :00 hold far more jobs than others. Dispatchers prefetch upcoming buckets, more shards per bucket spread the load, and the notification service queues and sends at its own rate. A reminder delivered 20 seconds late is fine; one delivered 20 minutes late is skipped (it's no longer useful) and counted as a failure.

**Idempotency.** Each reminder has a natural key (event, occurrence, offset, user). The notification service deduplicates on it, so a dispatcher that crashes and re-reads a bucket doesn't send the same reminder twice.

### Range queries and sync

**Calendar views** read, for each visible calendar, single events by `(calendar_id, start_utc)` overlapping the window and series by `(calendar_id, start_utc, series_end_utc)` overlapping the window, plus the attendee index for invited events. Everything for one calendar is on one shard (sharded by `calendar_id`), so a view across 5 calendars is a handful of indexed reads. Recently viewed weeks are cached per user.

**Sync for mobile and third-party clients.** Every change to a calendar appends an entry to its change log with an increasing sequence. A client keeps a **sync token** (the last sequence it saw) and asks for changes since then: updated and deleted events (deletions are kept as tombstones for a while). Clients expand recurrences themselves for offline viewing, using the same rule and time zone semantics. If a token is too old (the log was compacted), the client performs a full resync.

## Evaluation

| Risk | Effect | Mitigation |
|---|---|---|
| Endless recurring events | Infinite rows, expensive edits | Rule plus exceptions, expanded on read; bounded derived expansions only |
| Local times without zones | Wrong times for travellers and other attendees | Local time + IANA zone as truth; UTC derived |
| DST and rule changes | Meetings shift by an hour | Expansion in local time; recompute derived UTC when tzdata changes |
| Reminder discovery | Full scans every minute | Minute-bucketed reminder index; rolling scheduling for series |
| Reminder spikes | Late reminders at :50 and :20 | Prefetching, more shards per bucket, queued delivery, staleness cutoff |
| Free/busy cost | Expanding many calendars per query | Per-user busy index for 12 months, updated from change events |
| Permission leaks | Private details shown | ACL and visibility checks on every read in the calendar service |
| Concurrent edits | Lost changes | Version checks with `If-Match` |

## Distinctive Component

**Intent as the source of truth, everything else derived.** Events store what users mean: "Mondays at 9:00 in New York, no end date", with exceptions for the weeks that differ. Occurrences, UTC instants, busy intervals and reminder fire times are all computed from that, in the event's own time zone, and stored only as bounded, rebuildable indexes. That's why a daylight-saving change or a government's new time zone rules is a recomputation rather than a data-corruption incident, why an endless series costs one row, and why reminders can be found by reading one minute's bucket instead of scanning a hundred billion events.

## With More Time

- **Room and resource booking** with conflict checks (exclusion constraints, 10.5).
- **Smart scheduling** that learns preferences (no meetings before 10, focus time).
- **Out-of-office and working-location** events affecting free/busy.
- **Federated free/busy** with other providers.
- **Natural-language event creation.**
- **Data residency** for organisations in specific regions.

## Trade-offs

- **Expand on read vs materialise:** no infinite rows and cheap series edits, at the cost of expansion work on each read; bounded derived expansions recover speed where needed.
- **Local time + zone vs UTC only:** preserves intent across DST and rule changes, at the cost of more complex code and recomputation jobs.
- **Fan-out of invitations vs reading organisers' calendars:** fast, local attendee views at the cost of write amplification for large events.
- **Busy index vs computing on demand:** fast free/busy at the cost of keeping another derived index current.
- **Rolling vs full reminder scheduling:** bounded job tables at the cost of scheduling at dispatch time.
- **Version-checked stale jobs vs deleting jobs on edit:** simpler edits at the cost of some skipped reads at dispatch.

## Gotchas

- **Expanding recurring events into rows forever.** Endless series have no last row, edits rewrite thousands of rows, and time zone changes invalidate them. Store the rule and exceptions, expand on read, and keep only bounded, derived expansions.
- **Storing local times without a time zone.** The time is ambiguous for anyone elsewhere and can't be converted when rules change. Store local time plus an IANA zone, derive UTC, and treat all-day events as dates.
- **Finding due reminders by scanning every event.** It's a full scan of the biggest table every minute. Write computed fire times into a minute-bucketed reminder index and roll recurring reminders forward one occurrence at a time.
- **Recurring events stored as a UTC interval,** drifting an hour at DST changes.
- **Using fixed offsets or abbreviations** ("EST") instead of IANA zone names.
- **All-day events stored as midnight-to-midnight instants.**
- **Showing private event details** to readers of a shared calendar.
- **Editing "this and following" by rewriting the whole series** instead of splitting it.

## Interview Questions

**Q (High): How do you store a weekly meeting with no end date?**

Answer: As one series row with the first occurrence's local start and end, its IANA time zone, and an RRULE like `FREQ=WEEKLY;BYDAY=MO`, with no `UNTIL`. Cancelled occurrences are EXDATEs; modified ones are exception rows pointing at the series and the original occurrence. Views find series whose range overlaps the window (an endless series overlaps everything after its start) and expand occurrences on read. If free/busy or reminders need precomputed occurrences, a background job keeps a bounded 12-month expansion as a derived index.

The trap: Expanding recurring events into rows forever.

**Q (High): How do you store event times?**

Answer: Local wall time plus an IANA zone, such as 09:00 `America/New_York`, as the source of truth, with a derived UTC instant for indexing and range queries. All-day events are dates with no zone. Recurrences are expanded in the event's zone, so a 9:00 meeting stays at 9:00 local through DST changes, and if the zone's rules change, derived UTC values for future events are recomputed. A bare local time is ambiguous; UTC alone loses the intent.

The trap: Storing local times without a time zone.

**Q (High): How do you find which reminders to send each minute?**

Answer: Not by scanning events. When events or reminder settings change, compute fire times and insert them into a reminder index partitioned by minute bucket and shard, with the event version. Dispatchers read the current minute's bucket for their shards, skip jobs whose event version is stale or whose user declined, and send through the notification service with an idempotency key. Recurring series schedule only the next occurrence's reminder and roll forward when it fires.

The trap: Finding due reminders by scanning every event.

**Q (High): A weekly 9:00 New York meeting has attendees in London. What happens when the clocks change?**

Answer: The series is expanded in `America/New_York`, so every occurrence is 9:00 New York time, converted to UTC with that date's offset. New Yorkers always see 9:00. Londoners usually see 14:00, but 13:00 during the weeks in March and October/November when the US and UK change clocks on different dates. That's correct, because the meeting is anchored to New York. If it had been stored as a fixed UTC time, it would move to 8:00 or 10:00 for New Yorkers.

The trap: Storing recurring events as UTC times plus a fixed interval.

**Q (High): How do you find a free 30-minute slot for 10 people next week?**

Answer: Check the requester may see each person's free/busy. Read each person's busy intervals for the week from the busy index, a derived list of their events and expanded recurrences in UTC, excluding free and declined events. Merge them into one sorted list of busy intervals, walk the gaps, and keep gaps of at least 30 minutes that fall inside everyone's working hours (each computed in that person's zone). Rank the candidates and return a few.

The trap: Loading and expanding every attendee's full calendars on every query.

**Q (Medium): How do shared calendars and private events work?**

Answer: Each calendar has an ACL of principals (users, groups, domains) with roles: owner, writer, reader, or free/busy only. On every read, the calendar service checks the viewer's role for each calendar and returns full details, busy blocks only, or nothing. Events marked private appear as "busy" to readers. Checks run in the service that owns the data, with short-lived caching invalidated when ACLs change.

The trap: Checking permissions only when the calendar list is loaded, not when events are read, or leaking private titles through free/busy.

**Q (Medium): How do invitations appear on attendees' calendars?**

Answer: The event has one canonical copy on the organiser's calendar. An outbox event drives a fan-out worker that writes an attendee entry on each attendee's calendar shard (times for indexing, response, personal reminders), so each attendee's view reads only their own shard. Responses update the attendee entry and the canonical attendee list and notify the organiser; organiser edits propagate to attendee entries. Very large group invites fan out in batches or expand group membership at read time.

The trap: Making every attendee's view query the organisers' shards.

**Q (Medium): A country abolishes daylight saving time with three weeks' notice. What do you do?**

Answer: Deploy the updated time zone database everywhere (servers and clients), then run a job that recomputes derived UTC fields for future events in that zone: single events' `start_utc`, series ranges, the busy index and pending reminder jobs. Because local time plus zone is stored, the intended times ("9:00 local") are known and nothing is lost. Past events stay as they happened. Attendees in other zones see the meetings shift, which is correct.

The trap: Having stored only UTC, so there's no way to know which events were meant to be at a local time.

**Q (Medium): Thousands of reminders are due at 09:50:00. How do you deliver them on time?**

Answer: The 09:50 bucket is split across many shards, each owned by a dispatcher, so reading it is parallel. Dispatchers prefetch upcoming buckets a minute ahead. They hand reminders to the notification service, which queues and sends them with deduplication by (event, occurrence, offset, user). Delivery within tens of seconds is fine; reminders more than a few minutes late are dropped and counted.

The trap: One scheduler process reading one big bucket sequentially, so reminders arrive after the meeting started.

**Q (Medium): How do you edit "this and all following" occurrences?**

Answer: Split the series. The original series gets an `UNTIL` just before the chosen occurrence; a new series starts at that occurrence with the edited properties and the remaining rule (adjusting `COUNT` if used). Exceptions after the split move to the new series or are dropped if the edit makes them meaningless. Both writes happen in one transaction with a version check, and attendees receive an update.

The trap: Rewriting every materialised occurrence, or editing the original series and changing past occurrences too.

**Q (Low): How do mobile clients stay in sync and work offline?**

Answer: Each calendar has a change log with increasing sequence numbers. Clients hold a sync token and fetch changes since it: updated events and tombstones for deletions. They store events locally and expand recurrences themselves with the same rule and time zone semantics as the server. If a token is too old, the client does a full resync. Offline edits are sent with the event version and rejected with a conflict if someone else changed it meanwhile.

The trap: Re-downloading whole calendars on every sync, or clients expanding recurrences with different DST rules from the server.

## Mid vs Senior vs Staff

- **Mid-level:** tables for calendars and events, recurring events with a rule, UTC timestamps, a scheduled job for reminders, sharing with permissions.
- **Senior:** rule plus exceptions with expansion on read and series splitting; local time plus IANA zone with derived UTC; DST behaviour of recurrences; a minute-bucketed reminder index with rolling scheduling and stale-job checks; a busy index with interval merging; invitation fan-out; ACL checks on every read.
- **Staff:** treats every precomputed structure as derived and rebuildable from stored intent, with recomputation paths for tzdata changes; defines consistent policies for ambiguous and nonexistent times across server and clients; plans fan-out trade-offs for huge events and federated scheduling.

## Self-Assessment

- [ ] Model a recurring event with a rule, EXDATEs and exceptions, and expand it for a window.
- [ ] Explain what to store for times, all-day events and multi-zone events, and why.
- [ ] Show how a recurring meeting behaves across DST for attendees in two zones.
- [ ] Design the reminder index, rolling scheduling and spike handling.
- [ ] Implement interval merging and slot finding for free/busy.
- [ ] Design calendar sharing, private events and invitation fan-out.

## Links

- **Reuses:** [5.17 Task scheduler](../phase-05-building-blocks/17-task-scheduler.md), [6.1 Data modeling](../phase-06-databases/01-data-modeling.md), [9.2 Authorization](../phase-09-security-and-operations/02-authorization.md)
- **Next:** [11.31 Deployment system](31-deployment-system.md)
