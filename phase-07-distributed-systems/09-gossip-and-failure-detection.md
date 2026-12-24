# 7.9 Gossip and Failure Detection

## Quick Reference

| | |
|---|---|
| Failure detection | Decide a node is down because it stopped responding. It can't be certain: slow, paused, partitioned and dead all look the same from outside |
| Phi accrual | Instead of a fixed timeout, compute a suspicion level from the history of heartbeat arrival times, so the threshold adapts to normal jitter |
| Gossip | Each node periodically swaps its view of the cluster with a few random peers; news reaches every node in O(log N) rounds with constant work per node |
| SWIM | Probe one random member per period; if it doesn't answer, ask a few others to probe it; mark it suspect before dead, and let it refute |
| Biggest trap | Declaring a node dead too quickly and triggering an expensive rebalance or failover for what was only a pause or a load spike |

## What Is This?

Every cluster needs to know which of its members are alive. A key-value store routes requests only to live replicas (5.6); a database promotes a follower when the leader dies (6.7); a load balancer stops sending traffic to a crashed backend; a scheduler reassigns a dead worker's tasks.

Two pieces of machinery provide this:

- A **failure detector** decides, from the absence of messages, that a node has probably failed.
- A **membership protocol** spreads that decision, and news of nodes joining and leaving, to the rest of the cluster.

**Gossip** is the usual way to spread membership in large peer-to-peer clusters such as Cassandra, ScyllaDB and Riak, and in HashiCorp's Consul and Serf (through the memberlist library, which implements **SWIM**). Smaller systems often use a central coordinator instead: every node keeps a session alive with ZooKeeper or etcd (7.4), and the session's expiry is the failure detection.

## Why Does It Exist?

A remote node can't announce that it has crashed. Silence is the only signal, and silence is ambiguous (2.9): the node may have crashed, or it may be in a long garbage-collection pause, its network link may be congested or partitioned, or it may be so overloaded that its replies are seconds late. A failure detector has to decide when silence has gone on long enough to act on, and every choice trades two kinds of error:

- **Too slow** (long timeouts): requests keep going to a dead node, failing or timing out, and recovery (failover, re-replication) starts late.
- **Too fast** (short timeouts): live nodes are declared dead. The actions that follow are expensive and sometimes harmful: re-replicating terabytes, failing over a database, moving load onto the remaining nodes, which may then also slow down and be declared dead in turn.

Spreading the result also has a scaling problem. In a cluster of N nodes where everyone heartbeats everyone, there are N × (N − 1) messages per interval: with 1,000 nodes and one heartbeat per second, about a million messages per second, and every node tracking 999 others. That doesn't scale, and the load grows with cluster size even when nothing is happening.

Gossip and SWIM keep the per-node work constant as the cluster grows, and adaptive detectors such as phi accrual reduce false alarms without slowing down real detection.

**Check yourself:** A node's heartbeats normally arrive every 1 second, give or take 50 ms. During a deploy, CPU spikes and heartbeats arrive up to 4 seconds apart. With a fixed 3-second timeout, what happens to the node, and to the nodes that pick up its load?

## How It Works

### Heartbeats and timeouts

The simplest detector: each monitored node sends a heartbeat every interval (or answers a ping), and the monitor declares it failed if nothing arrives for a timeout, typically several intervals. Choosing the timeout:

- It must exceed the normal worst-case gap between heartbeats, including GC pauses, scheduling delays and network jitter, or live nodes are declared dead regularly.
- It bounds how quickly real failures are noticed.

The problem with a **fixed** timeout is that the normal worst case isn't fixed. Under load, heartbeats arrive later: the process is busy, the network is congested, garbage collection runs more often. A timeout that's comfortable at idle starts **flapping** at peak, marking nodes down and up repeatedly. Each "down" shifts traffic to other nodes, which increases their load, delays their heartbeats, and can cascade into a cluster-wide outage, exactly when load is highest.

Two practical defenses, even with simple timeouts:

- Handle heartbeats on a separate thread or with priority, so a busy request queue doesn't delay them.
- Add hysteresis: require a node to be healthy for a while before marking it back up, so it doesn't flap.

### Phi accrual failure detection

The **phi (φ) accrual detector** (Hayashibara and others, 2004) replaces "dead or alive" with a continuous suspicion level. It keeps a sliding window of recent heartbeat inter-arrival times, models their distribution, and computes:

φ = −log₁₀(probability that a heartbeat would arrive this late or later, given recent history)

So φ = 1 means a live node's heartbeat would arrive this late about 10% of the time; φ = 2 means 1%; φ = 8 means about one in a hundred million. That's how often suspecting at this point would be a mistake, if the recent history is representative. Applications pick a threshold (Cassandra and Akka both default to 8) and act when φ exceeds it.

```typescript
// Phi accrual detector, assuming roughly normal heartbeat intervals, as Akka does. Cassandra instead
// assumes exponential inter-arrival times, so its phi depends only on the mean interval.
class PhiAccrualDetector {
  private intervals: number[] = [];
  private last?: number;

  constructor(private windowSize = 1000, private minStdDevMs = 100) {}

  heartbeat(now = performance.now()): void {
    if (this.last !== undefined) {
      this.intervals.push(now - this.last);
      if (this.intervals.length > this.windowSize) this.intervals.shift();
    }
    this.last = now;
  }

  phi(now = performance.now()): number {
    if (this.last === undefined || this.intervals.length === 0) return 0;
    const n = this.intervals.length;
    const mean = this.intervals.reduce((a, b) => a + b, 0) / n;
    const variance = this.intervals.reduce((a, b) => a + (b - mean) ** 2, 0) / n;
    const std = Math.max(Math.sqrt(variance), this.minStdDevMs);
    const z = (now - this.last - mean) / std;
    const pLater = 1 - 1 / (1 + Math.exp(-z * (1.5976 + 0.070566 * z * z))); // approx. normal tail
    return -Math.log10(Math.max(pLater, 1e-300));
  }
}

// const suspected = detector.phi() > 8;
```

Why it's better than a fixed timeout: the threshold is in units of "how unusual is this silence", so it adapts to each link's normal behavior. On a link where heartbeats are steady, a short silence is already suspicious and detection is fast. On a jittery link, or while load raises the variance, the same φ threshold corresponds to a longer wait, so false positives don't climb. Implementations add a floor on the standard deviation and an "acceptable pause" allowance, so a perfectly regular history doesn't make one slightly late heartbeat look catastrophic. Note the detector measures intervals with a monotonic clock (7.3).

It's still a timeout underneath, and it can't distinguish a pause from a crash. It just picks the timeout more intelligently.

### Gossip-based membership

In a **gossip** (epidemic) protocol, every node runs a simple loop:

1. Every round (say, once a second), pick one or a few random peers.
2. Exchange state: each node's view of every member, such as its address, status and a heartbeat counter or version.
3. Merge: for each member, keep whichever information is newer.

```mermaid
graph LR
  subgraph Round1["Round 1"]
    A1((A knows X)) --> B1((B))
  end
  subgraph Round2["Round 2"]
    A2((A knows X)) --> C2((C))
    B2((B knows X)) --> D2((D))
  end
  subgraph Round3["Round 3"]
    A3((A knows X)) --> E3((E))
    B3((B knows X)) --> F3((F))
    C3((C knows X)) --> G3((G))
    D3((D knows X)) --> H3((H))
  end
  Round1 --> Round2 --> Round3
```

Each round, roughly every node that knows the news tells another, so the number of informed nodes roughly doubles per round (more with a larger fan-out), and the news reaches all N nodes in O(log N) rounds with high probability. For 1,000 nodes and one-second rounds, that's on the order of ten seconds. Per-node work is constant (a few messages per round) however large the cluster is, and there's no central component to fail. Gossip is robust because each piece of news travels by many redundant random paths, so lost messages and failed nodes don't stop it.

**Versioning state.** Each node's own entry carries a **generation** (set when the node starts, for example its start time) and a **version** or heartbeat counter it increments regularly. When two views disagree, the higher generation wins, then the higher version. A restarted node gets a higher generation, so its fresh state replaces stale gossip about its previous incarnation.

**Failure detection with gossip:** a node's heartbeat counter spreads through gossip. If a node's counter hasn't increased for a while (as seen locally), that node is suspected. Cassandra combines this with a phi accrual detector on each node: every node decides locally, for its own routing, whether a peer is up.

**Seeds:** new nodes need somewhere to start, so each cluster lists a few **seed** nodes that joining members contact first. Nodes also gossip with seeds occasionally, which helps reconnect views if the cluster's knowledge splits.

**Variants:** **push** (send what you know), **pull** (ask what the peer knows) and **push-pull** (both, converging fastest). Gossip can also carry other cluster-wide data: schema versions, load figures, token ownership on the ring (7.1).

### SWIM

**SWIM** (Scalable Weakly-consistent Infection-style Membership, Das, Gupta and Motivala, 2002) separates failure detection from dissemination, and improves both:

**Failure detection by probing:**

1. Each protocol period (say 1 second), a member pings one other member, chosen by walking through a randomly shuffled member list, so every member is probed within a bounded time.
2. If no ack arrives within a short timeout, it asks k other members (typically 3) to ping the target on its behalf: an **indirect probe** (`ping-req`).
3. If none of them gets an ack either, the target is marked **suspect**.

```mermaid
sequenceDiagram
  participant A as Member A
  participant T as Target T
  participant B as Member B
  participant C as Member C
  A->>T: ping
  Note over A,T: no ack within timeout (lost packet? slow link from A?)
  A->>B: ping-req(T)
  A->>C: ping-req(T)
  B->>T: ping
  T-->>B: ack
  B-->>A: ack (via B)
  Note over A: T is alive: the problem was A's path to T
```

The indirect probe is the key idea: a missed ack might be a problem with the link between A and T, or with A itself, rather than with T. Asking others to check from different network paths filters out those false positives.

**Suspicion before death:** a suspect member isn't declared dead immediately. The suspicion is spread to the cluster, and if the suspect member hears it, it **refutes** it by broadcasting that it's alive with a higher **incarnation number**. Only if no refutation arrives within a suspicion timeout is it declared dead. This gives a slow or briefly paused member a chance to clear its name.

**Dissemination by piggybacking:** membership updates (joined, suspect, alive, dead) are attached to the ping and ack messages already being sent, rather than sent separately. Each update is piggybacked a limited number of times (proportional to log N), which spreads it to the whole cluster like gossip, at no extra message cost.

Properties: each member sends a constant number of messages per period regardless of cluster size, a failure is first detected on average within about one and a half protocol periods, and false positives are low thanks to indirect probes and suspicion.

HashiCorp's memberlist (used by Consul and Serf) implements SWIM with extensions called **Lifeguard**: a member that is itself struggling (missing acks for its own pings, receiving refutations about itself) increases its own timeouts, because it's more likely to be the slow one; and suspicion timeouts shorten as more members independently confirm a suspicion. These reduced false positives substantially in production clusters.

### Down for routing versus dead for good

The most important design decision isn't the detector, it's what happens when it fires. Separate two levels:

1. **Suspected or down (fast, cheap, reversible):** stop routing new requests to the node, retry elsewhere, serve from other replicas. If it's wrong, little is lost; the node comes back and traffic resumes. Seconds of silence can justify this.
2. **Dead (slow, expensive, often manual):** remove the node from the ring, re-replicate its data to restore the replication factor, reassign its shards or leadership permanently. Streaming a node's terabytes to others takes hours and loads the whole cluster; doing it for a node that was only paused, then doing it again in reverse, is pure damage. This level should wait minutes, or for an operator.

Real systems reflect this:

- Cassandra marks unresponsive nodes down for routing within seconds, but never removes a node from the ring automatically; an operator runs a remove or replace operation. Hinted handoff (7.2) covers writes for down nodes up to a few hours.
- HDFS marks a DataNode dead only after about 10.5 minutes without heartbeats, and only then starts re-replicating its blocks.
- Kubernetes marks a node `NotReady` within about a minute, but by default waits 5 more minutes before evicting its pods to other nodes.

**Check yourself:** In a SWIM cluster, member A's network card starts dropping half its packets. Without the Lifeguard extensions, what does A start believing about other members, and what does it tell the cluster?

## Trade-offs

- **Detection speed vs false positives:** shorter timeouts or lower φ thresholds find real failures sooner and declare more live nodes dead; longer ones do the opposite. Pick based on what the detector triggers: cheap reversible actions can afford fast detection; expensive ones need slow, confirmed detection.
- **Fixed timeout vs phi accrual:** a fixed timeout is simple and predictable but flaps when normal latency rises; phi accrual adapts to each link's behavior at the cost of tracking interval history and being harder to reason about in absolute seconds.
- **Gossip vs a central coordinator:** gossip has no single point of failure and constant per-node work, but views converge over seconds and are only eventually consistent (two nodes can briefly disagree about who is alive). A coordinator such as ZooKeeper gives one consistent view and simple session semantics, but it's a dependency that must stay available, and every node's liveness depends on its link to the coordinator.
- **All-to-all heartbeats vs gossip or SWIM:** all-to-all is simple and fast for a dozen nodes, but grows as N²; gossip and SWIM keep per-node load constant.
- **Suspicion and refutation:** fewer false positives, at the cost of slower confirmation of real deaths.

## Numbers to Know

- All-to-all heartbeats: N × (N − 1) messages per interval; 1,000 nodes at 1 per second ≈ 1 million messages per second.
- Gossip convergence: O(log N) rounds. About 10 rounds for 1,000 nodes; with 1-second rounds, around ten seconds.
- φ thresholds: φ = 1 ≈ 10% chance of a wrong suspicion, φ = 3 ≈ 0.1%, φ = 8 ≈ 10⁻⁸. Cassandra and Akka default to 8.
- SWIM in memberlist's LAN profile: a probe every second, 3 indirect probes on a miss.
- Kafka: consumers are removed from their group after `session.timeout.ms` (45 s by default) without heartbeats.
- HDFS: a DataNode is declared dead after about 10.5 minutes. Kubernetes: about 5 minutes after a node becomes unreachable before its pods are evicted.

## Gotchas

- **A fixed timeout that flaps under load.** Heartbeats slow down exactly when load peaks; a timeout tuned at idle starts marking live nodes down, which shifts load onto the rest and cascades. Use an adaptive detector (phi accrual), prioritize heartbeat handling, and add hysteresis before marking a node back up.
- **All-to-all heartbeats.** N² messages and N² state grow with every node added, until heartbeats themselves become significant load. Use gossip, SWIM, or a coordinator with per-node sessions.
- **Declaring nodes dead too quickly and triggering expensive rebalancing.** A GC pause or brief partition leads to terabytes being re-replicated, then moved back. Separate "down for routing" (fast) from "dead, rebuild its data" (slow, often manual), and wait minutes before the second.
- **Treating one observer's view as the truth.** A node with its own network problem sees everyone else as dead. Use indirect probes or require agreement before acting.
- **Measuring heartbeat intervals with the wall clock,** so an NTP step looks like a long silence (7.3).
- **Forgetting that a node declared dead may still be running** and acting: anything it does afterwards must be fenced (7.5).

**Check yourself:** Your database cluster fails over automatically after 5 seconds without heartbeats, and has failed over three times this month during traffic peaks with no hardware fault. What would you change?

## Interview Questions

**Q (Medium): How would you detect failed nodes in a 1,000-node cluster?**

Answer: Not with all-to-all heartbeats: that's about a million messages per second and every node tracking 999 peers. Use a protocol with constant per-node load. SWIM: each node pings one random member per period, asks a few others to probe it if there's no answer, marks it suspect if none succeed, and lets it refute the suspicion; membership changes are piggybacked on the ping traffic and spread like gossip in O(log N) rounds. Or gossip heartbeat counters and run a phi accrual detector on each node, as Cassandra does. A small cluster could instead rely on sessions with ZooKeeper or etcd. Whatever detects failures, its result should only stop routing at first; permanent removal and re-replication wait longer.

The trap: all-to-all heartbeats, which grow as N².

**Q (Medium): Why use a phi accrual detector instead of a fixed timeout?**

Answer: A fixed timeout has to be set for the worst normal delay, but normal delay changes: under load or GC pressure, heartbeats arrive later and more irregularly, so a timeout that's fine at idle starts flapping at peak, declaring live nodes dead and shifting load in a cascade. Phi accrual tracks the distribution of recent heartbeat intervals and computes how unlikely the current silence is, as φ = −log₁₀ of that probability. The threshold (say 8) is in units of surprise, so on a steady link it fires quickly, and when intervals become more variable it automatically waits longer. It doesn't remove the uncertainty, but it adapts the timeout to conditions.

The trap: a fixed timeout that flaps under load.

**Q (Low): A storage node misses heartbeats for 5 seconds. Should the cluster start re-replicating its data?**

Answer: No. Five seconds of silence is consistent with a GC pause, a brief network blip or an overloaded node. Mark it down for routing: send reads and writes to other replicas, store hints for its writes (7.2), and keep going. Re-replicating means streaming possibly terabytes across the cluster, which takes hours and adds load; if the node returns in a minute, all of that is wasted and may need reversing. Start re-replication only after a much longer period (HDFS waits about 10.5 minutes), or have an operator confirm the node is gone, as Cassandra requires.

The trap: declaring nodes dead too quickly and triggering expensive rebalancing.

**Q (Low): How does SWIM avoid false positives from a single bad link?**

Answer: When a member's direct ping to a target goes unanswered, it doesn't conclude the target is dead. It asks k other members to ping the target on its behalf; if any of them gets an ack, the target is alive and the problem was the path from the original member. If none succeed, the target becomes suspect, not dead: the suspicion spreads, and the target can refute it with a higher incarnation number if it's alive. Only an unrefuted suspicion becomes a death. Extensions like Lifeguard go further, making a member that's itself struggling slow down its own judgments of others.

The trap: treating a single observer's missed ack as proof of failure.

**Q (Low): How quickly does gossip spread information, and what affects it?**

Answer: Each round, every informed node tells one or more random peers, so the number of informed nodes roughly doubles (or more with a larger fan-out) each round, and everyone knows in O(log N) rounds with high probability. For 1,000 nodes, about 10 rounds; with one-second rounds, around ten seconds. It's faster with a larger fan-out, shorter intervals and push-pull exchange, and slower with packet loss or network partitions. The trade-off is bandwidth: more fan-out and faster rounds cost more messages per node. Because convergence takes seconds, different nodes can briefly disagree about membership, so anything that needs one agreed view, such as leader election, uses consensus instead (7.4).

The trap: assuming gossip gives every node the same view at the same moment.

**Q (Low): A node restarts and rejoins. How does gossip stop old information about it from overwriting the new?**

Answer: Each node's state carries a generation, set at startup (such as its start time), and a version or heartbeat counter it increments while running. When views are merged, the higher generation wins, and within a generation the higher version wins. A restarted node has a new, higher generation, so its fresh state replaces anything gossiped about its previous run, even if other nodes have high version numbers from before. SWIM uses incarnation numbers similarly, so a member can override a stale "suspect" or "dead" rumor about itself.

The trap: merging by version counter alone, so a restarted node's counter starting from zero loses to stale state.

## Self-Assessment

- [ ] Explain why a failure detector can't be certain, and the trade-off between detection speed and false positives.
- [ ] Explain how phi accrual computes suspicion and why it flaps less than a fixed timeout.
- [ ] Describe gossip-based membership, how state is versioned, and how long convergence takes.
- [ ] Walk through SWIM's direct and indirect probes, suspicion and refutation.
- [ ] Separate "down for routing" from "dead and rebuilt", with realistic waiting times for each.

## Links

- **Builds on:** [2.9 Failure models](../phase-02-fundamentals/09-failure-models.md)
- **Deeper in:** [5.6 Key-value store](../phase-05-building-blocks/06-key-value-store.md)
- **Next:** [7.10 Conflict resolution and repair](10-conflict-resolution-and-repair.md)
