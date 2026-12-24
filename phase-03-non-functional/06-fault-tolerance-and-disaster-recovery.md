# 3.6 Fault tolerance and disaster recovery

## Quick Reference

| | |
|---|---|
| RPO | Recovery Point Objective — how much data (by time) you can afford to lose |
| RTO | Recovery Time Objective — how long you can afford to be down |
| DR tiers | Backup and restore → pilot light → warm standby → active-active: each costs more to run and recovers faster with less data loss |
| Point-in-time recovery | Snapshot plus continuous log archive, so you can restore to just before a bad change |

## What Is This?

Fault tolerance is building a system that keeps working despite individual component failures (a disk, a rack, a server). Disaster recovery (DR) is the plan for when a failure is too big to just tolerate in place — a whole zone or region going down — and the system has to recover somewhere else. This topic is about redundancy at increasing scope (server → rack → zone → region) and the concrete plans, targets, and drills that turn "we have a DR plan" from a document into something that actually works.

## Why Does It Exist?

Redundancy at one scope doesn't protect against a failure at a larger scope: replicating across servers in the same rack doesn't help if the rack loses power; replicating across racks in the same zone doesn't help if the zone floods or loses its network. DR planning exists to make explicit, in advance, exactly how much data loss and downtime are acceptable (RPO/RTO) and what tier of standby infrastructure is actually funded to meet those targets — because without that, "we have backups" can still mean an unacceptable outcome if nobody worked out how long restoring them would actually take.

**Check yourself:** If all of a system's replicas live in the same availability zone, what failure scope are they protected against, and what aren't they?

## How It Works

### Redundancy by server, rack, zone and region

Each scope requires redundancy to actually span it:

```mermaid
graph TB
  subgraph RG["Region: survives only with a second region"]
    subgraph ZN["Zone: survives only with replicas in other zones"]
      subgraph RK["Rack: survives only with replicas in other racks"]
        SV["Server: survives with a second server"]
      end
    end
  end
```

Redundant servers in the same rack survive a single server dying, but not a rack-level power or network failure. Redundant racks in the same zone survive that, but not a zone-wide outage (a whole data center losing power, cooling, or connectivity). Redundant zones in the same region survive that, but not a region-wide event (a natural disaster, a region-wide cloud provider outage, a regional network partition). Only multi-region redundancy survives a region going down entirely — and multi-region is the most expensive and operationally complex tier, which is why most systems pick a scope based on what failure probability and cost they're actually willing to accept, not by maximizing redundancy everywhere.

Spreading across scopes is how you make 3.2's independence assumption true. Replicas in different zones fail independently of a zone's power; they do not fail independently of a bad deploy, a config push or a bug that all of them run. Those correlated causes are controlled differently: roll changes out one zone or one cell at a time, so a bad change has a small blast radius before it reaches the rest.

### RPO and RTO

- **RPO (Recovery Point Objective)**: how much data, measured in time, you can afford to lose. An RPO of 1 hour means recovery can restore to a point no more than 1 hour before the disaster — anything written in that last hour may be gone.
- **RTO (Recovery Time Objective)**: how long you can afford to be down before service is restored. An RTO of 4 hours means the business has accepted up to 4 hours of downtime during a disaster recovery event.

These are business/product decisions disguised as technical ones — they should come from asking "what does it actually cost the business per hour of downtime, and per hour of lost data?" and sizing the DR investment to match, not from guessing a number that sounds reassuring.

### Backups and point-in-time recovery

A backup is a snapshot; **point-in-time recovery (PITR)** extends this by keeping enough incremental data (e.g. a continuous write-ahead log) to restore to *any* point in time within a retention window, not just the moment of the last full snapshot. PITR is what makes a tight RPO achievable without needing extremely frequent full snapshots — the log fills the gap between them.

### DR tiers

From cheapest/slowest to most expensive/fastest:

| Tier | What it is | Typical RTO | Typical RPO |
|---|---|---|---|
| Backup and restore | Data is backed up; recovery means provisioning new infrastructure and restoring from backup | Hours to days | Time since the last backup, or minutes with log shipping (PITR) |
| Pilot light | A minimal version of core infrastructure (e.g. just the database, kept in sync) runs in the DR site; everything else is provisioned and scaled up only when needed | Tens of minutes to hours | Seconds to minutes (replication lag) |
| Warm standby | A smaller-scale but fully functional copy runs continuously in the DR site; failover means scaling it up to full capacity | Minutes | Seconds to minutes (replication lag) |
| Active-active (multi-site) | Full-capacity infrastructure is already running and serving traffic in another site | Seconds to low minutes | Near zero, but not zero if cross-region replication is asynchronous |

Each tier up costs more to run continuously, in exchange for a tighter achievable RTO. RPO is set mostly by how data reaches the other site, not by the tier: asynchronous cross-region replication loses whatever hadn't arrived when the primary region failed, even in active-active. Getting RPO to zero needs synchronous writes across regions, which adds a cross-region round trip to every write (3.5's Numbers to Know). Choosing a tier means matching it to the RTO the business actually needs, rather than defaulting to the cheapest or most expensive option without that comparison.

```mermaid
graph LR
  B["Backup and restore: cheap, slow"] --> P[Pilot light]
  P --> W[Warm standby]
  W --> A[Active-active: expensive, fast]
```

### Failover drills and chaos engineering

A DR plan that's never been exercised is a hypothesis, not a capability (echoing 3.2's point about untested failover). **Failover drills** are scheduled, deliberate exercises of the actual recovery process — restoring from a real backup, actually failing over to the standby site — specifically to find out what the plan missed before a real disaster forces that discovery. **Chaos engineering** goes further, deliberately injecting failures (killing instances, blocking network paths) into production or near-production environments on an ongoing basis, to continuously verify that fault tolerance and recovery mechanisms work under conditions closer to a real, unplanned failure than a scheduled drill can fully simulate.

**Check yourself:** If a company's RTO target is 15 minutes but its chosen DR tier is "backup and restore," is that combination realistic?

## Trade-offs

Each DR tier trades ongoing operational cost against recovery speed — active-active is expensive to run continuously (duplicate full capacity, sitting mostly idle in normal operation) but recovers almost immediately; backup-and-restore is nearly free to maintain but can take hours or days to actually recover from, during which the business is down. The right choice depends on what a unit of downtime and a unit of lost data actually cost — a system where an hour of downtime costs very little should not pay for active-active redundancy it doesn't need, and vice versa.

## Numbers to Know

- RTO/RPO have no universal "right" number — they're derived from the actual cost of downtime/data loss to the specific business, and should be stated as an explicit target before any DR tier is chosen.
- Rough RTO bands by tier: backup and restore (hours–days), pilot light (tens of minutes–hours), warm standby (minutes), active-active (seconds–low minutes).
- RPO: asynchronous cross-region replication usually lags by seconds, so that's the data lost in a regional failover; nightly snapshots alone mean up to 24 hours.

## Gotchas

- Backups that have never been restored — a backup's value is entirely in the restore working; an unverified backup might be corrupted, incomplete, or simply take far longer to restore than assumed.
- Backups that an attacker or a bad script can delete — if the credentials that run production can also delete the backups, ransomware or a mistaken cleanup job takes both. Keep copies immutable (object lock or write-once retention) and in a separate account.
- RPO and RTO targets the architecture can't actually meet — stating a 15-minute RTO while relying on a backup-and-restore tier that realistically takes hours is a plan that will fail exactly when it's needed.
- A recovery plan that depends on the failed region — e.g. a runbook stored only in a system hosted in the same region that just went down, or a DNS failover process that itself depends on infrastructure in the affected region.

**Check yourself:** A company's disaster recovery runbook is stored in a wiki hosted in the same region their primary database runs in. What's wrong with that, specifically?

## Interview Questions

**Q (High): What are RPO and RTO, and how should they actually be decided?**

Answer: RPO (Recovery Point Objective) is how much data, measured in time, the business can afford to lose in a disaster — how far back recovery is allowed to roll. RTO (Recovery Time Objective) is how long the business can afford to be down before service is restored. Both should be set by estimating the real cost of data loss and downtime to the business (lost revenue, compliance exposure, user trust), then choosing a DR tier (backup and restore, pilot light, warm standby, active-active) that can actually meet those targets — not picked as an aspirational number disconnected from what the architecture can deliver.

The trap: stating an aggressive RTO/RPO target without checking whether the chosen DR tier's realistic recovery time and data-loss window actually meet it.

**Q (High): What's the difference between pilot light, warm standby, and active-active, and what does each cost?**

Answer: Pilot light keeps only a minimal core (often just the database, kept in sync) running in the DR site, with everything else provisioned and scaled up on demand during an actual disaster — cheap to run, but recovery still takes real time to spin up the rest. Warm standby runs a smaller but fully functional copy of the whole system continuously, scaled up to full capacity on failover — faster recovery, at the cost of running real infrastructure continuously even when not needed. Active-active runs full redundant capacity in another site already, serving traffic or ready to immediately — fastest recovery, but the most expensive, since it means paying for duplicate full capacity continuously.

The trap: picking active-active by default "to be safe" without weighing whether the actual RTO requirement justifies that ongoing cost over a cheaper tier.

**Q (High): Your primary region goes down. Your failover runbook is in a wiki hosted there, your backups are in the same region, and failover is triggered from a deploy tool running there. What's wrong?**

Answer: The recovery plan depends on the thing that failed. Everything needed to recover must survive the disaster it's for: backups copied to another region (and ideally another account, so a compromised account can't delete both); runbooks available offline or hosted elsewhere; the failover controls, DNS changes and deploy pipeline operable from outside the failed region; credentials and break-glass access that don't depend on the region's identity service. Then test it by simulating the region being unreachable, not just by restoring a backup while everything else is up.

The trap: a recovery plan that depends on the failed region. It looks complete in a document and fails at the first step of a real regional outage.

**Q (Medium): Why is an untested backup not actually a guarantee of recoverability?**

Answer: A backup's only value is in the restore succeeding when needed — and a backup process can silently produce corrupted, incomplete, or outdated snapshots without anyone noticing until a real restore is attempted. Regularly testing restores (and timing them, to validate the RTO is actually achievable) is the only way to know the backup strategy works, rather than assuming it does because the backup job reports success.

The trap: treating "we take backups" as equivalent to "we can recover," when the backup job succeeding says nothing about whether the restore process works or how long it actually takes.

**Q (Medium): What is point-in-time recovery, and what does it need?**

Answer: The ability to restore a database to any moment, say 14:32:10, just before someone ran a bad `DELETE`. It needs a periodic full backup (a snapshot) plus a continuous archive of the write-ahead log (or binlog) since that snapshot. To restore, you load the snapshot and replay the log up to the chosen moment. The RPO is how often log segments are shipped off the server (often seconds to a few minutes); the RTO depends on snapshot size and how much log must be replayed, which is why snapshots are taken often enough to keep replay short. Replication doesn't give you this: a replica applies the bad delete within milliseconds.

The trap: relying on nightly snapshots alone. They give an RPO of up to 24 hours, and if the bad change happened at 23:00, the most recent snapshot may already contain it.

**Q (Medium): How do you test failover and disaster recovery without causing the outage you're trying to prevent?**

Answer: Increase scope gradually. Start with restores of backups into an isolated environment on a schedule, checking the data and timing the restore. Then fail over in staging. Then do planned failovers in production during working hours, with people watching and a clear abort step: fail over one database, drain one zone, then a whole region. Chaos engineering tools automate this by injecting faults (killing instances, adding latency, cutting network paths) against a small, controlled share of traffic, with automatic stop conditions tied to the SLO. Each drill records the real RTO and RPO and the problems found, and those feed back into the plan.

The trap: running the first full failover during a real incident. Drills are how you find the hidden dependency or the stale configuration while you still have a working primary to fall back to.

**Q (Low): Why would redundancy across racks within a single availability zone fail to protect against a disaster recovery scenario?**

Answer: Rack-level redundancy protects against a single rack's power, network, or hardware failure, because other racks in the same zone keep serving. It does nothing against a failure that affects the entire zone at once — a zone-wide power or network outage, a natural disaster affecting the whole data center — because every rack in that zone goes down together. Disaster recovery planning specifically targets failures at a scope larger than what the system's normal redundancy already covers, which is why DR plans typically require resources in a genuinely separate zone or region.

The trap: assuming "we have redundancy" is a complete answer to a disaster-recovery question without specifying the scope that redundancy actually covers.

## Self-Assessment

- [ ] I can state RPO and RTO precisely and explain how they should be derived, not guessed.
- [ ] I can name the four DR tiers in order of cost and recovery speed, with a rough RTO band for each.
- [ ] I can explain why an untested backup or recovery plan isn't a real guarantee.
- [ ] I can spot a recovery plan that secretly depends on the thing it's meant to recover from.

## Links

- **Builds on:** [3.2 Availability](02-availability.md), [3.3 Reliability and durability](03-reliability-and-durability.md)
- **Next:** [3.7 SLIs, SLOs and SLAs](07-slis-slos-slas.md)
