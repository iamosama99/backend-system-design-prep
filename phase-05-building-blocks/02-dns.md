# 5.2 DNS

## Quick Reference

| | |
|---|---|
| What it does | Turns a name (`api.example.com`) into an address (an IP), through a hierarchy of servers and caches |
| Resolution path | Stub resolver → recursive resolver → root → TLD (`.com`) → authoritative server for the domain |
| What controls caching | The record's TTL, but resolvers and clients don't always respect it |
| Traffic steering | GeoDNS, latency-based and weighted routing, health-checked failover; anycast at the network layer |
| Biggest trap | Expecting a DNS change to move traffic quickly when TTLs are long and clients cache longer |

## What Is This?

DNS (the Domain Name System) is the internet's distributed directory. Clients ask it "what is the address for this name?" and get back records: an IP address, another name to look up, a mail server, a piece of text. It's hierarchical (root servers know who runs `.com`, `.com` servers know who runs `example.com`) and heavily cached, which is what lets it handle trillions of lookups a day.

In system design, DNS matters in two ways: it's the first step of every request (2.1), with its own latency and failure modes, and it's the cheapest way to steer users between regions or data centers.

## Why Does It Exist?

Humans and configuration files need stable names; machines need IP addresses, and those addresses change as servers are replaced, moved or scaled. DNS separates the two: services publish a name once and change the address behind it whenever they need to. Because the mapping is controlled by whoever owns the domain, DNS also becomes a control point: by answering differently depending on who's asking or which region is healthy, the domain owner can direct traffic without clients knowing anything about the infrastructure.

**Check yourself:** If DNS had no caching at all, what would happen to the load on the root and `.com` servers, and to the latency of every request?

## How It Works

### The resolution path

```mermaid
sequenceDiagram
  participant C as Client (stub resolver)
  participant R as Recursive resolver
  participant Root as Root server
  participant TLD as .com TLD server
  participant A as Authoritative server (example.com)
  C->>R: api.example.com?
  R->>Root: api.example.com?
  Root-->>R: ask the .com servers (referral)
  R->>TLD: api.example.com?
  TLD-->>R: ask ns1.example.com (referral)
  R->>A: api.example.com?
  A-->>R: A 203.0.113.10, TTL 60
  R-->>C: 203.0.113.10
```

1. The application calls the operating system's **stub resolver**, which checks its local cache and then asks a configured **recursive resolver**: usually the ISP's, a corporate one, a public one (8.8.8.8, 1.1.1.1), or inside a cloud VPC, the provider's resolver.
2. The recursive resolver does the work. If it has nothing cached, it asks a **root server**, which refers it to the servers for the top-level domain.
3. The **TLD server** for `.com` refers it to the domain's **authoritative name servers**, as registered with the domain registrar.
4. The **authoritative server** returns the actual record, along with its TTL.
5. The resolver caches the answer (and the referrals along the way) and returns it to the client.

In practice the root and TLD referrals are almost always cached, so a cache miss usually costs one round trip from the resolver to the authoritative server: a few to tens of milliseconds. A cache hit at the resolver costs only the client-to-resolver round trip, and a hit in the OS or browser cache costs nothing.

### Caching and TTLs

Every record has a **TTL** (time to live) in seconds, set by the domain owner. Resolvers cache the answer for that long, then ask again. The TTL is a trade-off:

- **Long TTL (hours to a day):** fewer lookups, lower latency, less load on the authoritative servers, and the site keeps resolving even if the authoritative servers have a brief outage. But changes take that long to reach everyone.
- **Short TTL (30–60 seconds):** changes propagate quickly, which is what failover and traffic shifting need. But more lookups hit the authoritative servers, and more requests pay the lookup latency.

TTLs are advisory in practice. Some resolvers enforce a minimum TTL; some clients cache longer than told (a JVM running with a security manager caches successful lookups forever unless configured otherwise); browsers keep their own cache; and long-lived connections don't re-resolve at all, because the lookup only happens when a connection is opened. So after a DNS change, a tail of clients keeps using the old address well past the TTL.

A common practice is to lower the TTL a day or two before a planned migration, make the change, and raise it again once traffic has moved.

Failures are cached too. A lookup for a name that doesn't exist returns NXDOMAIN, and resolvers cache that negative answer for a time set in the zone's SOA record, so a record deleted by mistake stays "missing" for some users even after it's restored. In the other direction, many resolvers support serve-stale: if the authoritative servers can't be reached when a cached record expires, they keep answering with the expired record for a while rather than failing, which softens a provider outage.

### Record types

| Record | Maps | Used for |
|---|---|---|
| A / AAAA | Name → IPv4 / IPv6 address | The basic lookup |
| CNAME | Name → another name | Pointing `www.example.com` at `example.cdn-provider.net`; can't be used at the zone apex (`example.com` itself) |
| ALIAS / ANAME (provider-specific) | Apex name → another name, resolved by the provider | Pointing `example.com` at a load balancer's name |
| NS | Domain → its authoritative name servers | Delegation |
| MX | Domain → mail servers, with priorities | Email routing |
| TXT | Name → free text | Domain ownership checks, SPF and DKIM email security |
| SRV | Service → host and port, with priority and weight | Service discovery in some systems |
| CAA | Domain → which certificate authorities may issue certificates | Limiting who can issue TLS certificates |

### Traffic steering with DNS

Because the authoritative server can answer differently per query, DNS is often the first, coarsest layer of global load balancing (5.3):

- **GeoDNS:** answer based on where the query appears to come from: European users get the Frankfurt address, Asian users the Singapore one. The location is usually inferred from the recursive resolver's IP, which can be far from the user (a public resolver in another country). The EDNS Client Subnet extension lets resolvers pass part of the user's IP along to improve this.
- **Latency-based routing:** answer with the region that has the lowest measured latency from the resolver's network, rather than the geographically closest.
- **Weighted routing:** return different answers in set proportions, such as 95% to the current stack and 5% to a new one, for gradual migrations.
- **Health-checked failover:** the DNS provider probes each endpoint and stops returning unhealthy ones, so traffic moves to a standby or surviving region.

```mermaid
graph TB
  U1[User in Europe] --> R1[Resolver]
  U2[User in Asia] --> R2[Resolver]
  R1 --> AUTH[Authoritative DNS with geo + health checks]
  R2 --> AUTH
  AUTH -->|Frankfurt IP| EU[Frankfurt load balancer]
  AUTH -->|Singapore IP| AP[Singapore load balancer]
  HC[Health checker] -.-> EU
  HC -.-> AP
```

Every one of these is limited by caching: a change in the answer only affects new lookups, so failover by DNS takes at least one TTL plus the tail of clients that ignore it.

### Anycast

Anycast works at the network layer instead: the same IP address is announced from many locations through BGP, and the internet's routing sends each packet to the nearest announcing location. The root servers, public resolvers like 1.1.1.1 and 8.8.8.8, and CDN edges use it. For DNS itself, anycast makes the authoritative servers fast and resilient: a query goes to the nearest copy, and if one site fails, routes withdraw and traffic flows to the next nearest, typically within seconds to a minute and with no dependence on TTLs. Many global load balancers use anycast for the same reason. It works best for short exchanges like DNS queries; long-lived TCP connections can break if routing changes mid-connection.

### DNS round robin

Returning several A records for one name, in rotating order, spreads clients across servers. It's a cheap way to spread load, but it isn't load balancing in the full sense: DNS doesn't know which servers are healthy or busy unless the provider adds health checks; clients and resolvers cache one answer and stick with it for the TTL or longer; and many clients just take the first address. It's useful for spreading traffic across several load balancers, each of which does real balancing, rather than across individual app servers.

**Check yourself:** You fail over from region A to region B by changing a DNS record with a 300-second TTL. When will the last client stop sending traffic to region A?

### DNS as a dependency

Every request starts with a lookup, so DNS is on the critical path of everything: users reaching you, your services reaching each other, and your services reaching third parties. Failure modes include the DNS provider being attacked or having an outage (the 2016 DDoS on the Dyn DNS service made many large sites unreachable even though their servers were fine), a bad record pushed by mistake, an expired domain registration, and internal resolvers being overloaded. Mitigations:

- Use two independent DNS providers for important domains, both serving the same zone.
- Keep TTLs moderate rather than very short, so caches carry you through a short provider outage.
- Cache lookups in clients and services, and make resolvers redundant inside your own network.
- Manage records as code, with review and staged rollout, like any other production change.
- Monitor resolution from outside your network, not only your servers' health.

## Trade-offs

- **Short vs long TTLs:** short TTLs make failover and migrations faster but add lookup latency and load, and make you more exposed to a DNS provider outage. Long TTLs are resilient and fast for users but make changes slow. A common middle ground is 60–300 seconds for records that might need to move quickly, and hours for stable ones.
- **DNS steering vs anycast:** DNS steering is cheap and works with any infrastructure but is limited by caching and by not knowing exactly where the user is. Anycast reacts in seconds and routes on real network paths but needs BGP and many points of presence, so it's usually bought from a CDN or cloud provider.
- **Managed vs self-hosted authoritative DNS:** managed providers offer anycast, health checks and geo-routing; self-hosting gives control but means building all of that and defending against DDoS yourself.

## Numbers to Know

- Lookup latency: ~0 for a local cache hit, ~1–20 ms for a resolver cache hit, ~20–100+ ms for a full miss.
- Common TTLs: 60–300 seconds for records used in failover; 3,600–86,400 seconds for stable records.
- Real failover time with DNS: at least the TTL, plus a tail of clients that cache longer, often several times the TTL for a small fraction of traffic.
- Anycast failover: seconds to a minute as routes are withdrawn.
- There are 13 root server names (A to M), each served by many anycast instances worldwide.

## Gotchas

- Expecting fast failover with long TTLs: a record with a one-hour TTL means some users keep going to the dead region for an hour or more after the change. If DNS is the failover mechanism, the TTL has to be set short ahead of time, and even then a tail of clients lags.
- DNS round robin as load balancing: there are no health checks unless the provider adds them, clients cache one answer and stay on it, and load isn't spread by actual demand. Use it to spread traffic across load balancers, not to replace them.
- Forgetting DNS is a dependency that can take everything down: if the DNS provider fails or a bad record is published, healthy servers become unreachable. Use redundant providers for critical domains and treat record changes like code deploys.
- Long-lived connections don't re-resolve: a service with a connection pool to an old address keeps using it after the DNS change until the connections close.
- GeoDNS sees the resolver, not the user: a user on a public resolver may be routed to the wrong continent.

**Check yourself:** Your service resolves a database hostname once at startup and keeps a connection pool open. The database fails over and the DNS record is updated. What does your service do?

## Interview Questions

**Q (High): You use DNS to fail over from your primary region to a standby. The record's TTL is one hour. How long does the failover take?**

Answer: For most users, up to an hour after the record changes, plus the time to detect the failure and make the change. For a tail of users it's longer, because some resolvers and clients cache past the TTL and existing connections keep going to the old address until they're closed. If DNS is the failover mechanism, lower the TTL in advance (60 seconds is common for failover records), use health-checked failover so the record changes automatically, and accept that a small fraction of traffic still lags. For faster failover, use anycast or a global load balancer with a fixed IP, where the switch happens behind an address that doesn't change.

The trap: expecting fast failover with long TTLs. The DNS change is instant at the authoritative server, but caches all over the internet decide when users actually move.

**Q (High): Can you use DNS round robin instead of a load balancer?**

Answer: Only in a limited way. Returning several A records spreads new clients across addresses, but plain DNS has no idea whether a server is healthy or overloaded, so a dead server keeps receiving its share of traffic until someone removes it and caches expire. Clients cache one answer and stick to it, so load isn't spread evenly; a large corporate resolver can send thousands of users to the same address. And there's no connection draining, no per-request routing, and no retries. It works well one level up: round robin across several redundant load balancers, each of which balances properly across servers.

The trap: treating DNS round robin as load balancing. It distributes addresses, not load, and it can't react to failures faster than the TTL.

**Q (High): All your servers are healthy, but users can't reach your site. What would you check about DNS?**

Answer: Whether names are resolving at all, and to what, from several networks outside your own: is the authoritative provider up (a provider outage or DDoS makes you unreachable even with healthy servers), did someone publish a bad record or delete one, has the domain registration or a delegation (NS records at the registrar) expired or changed, and is DNSSEC failing validation because of a key problem? Inside your network, check whether your own resolvers are overloaded. Prevention: two authoritative providers, records managed as reviewed code, alerting on registration expiry, and monitoring resolution from outside.

The trap: forgetting DNS is a dependency that can take everything down. If the name doesn't resolve, server health doesn't matter.

**Q (Medium): How does GeoDNS decide which region to send a user to, and when does it get it wrong?**

Answer: The authoritative server looks at the source of the query, which is normally the user's recursive resolver, not the user, maps that IP to a location and returns the nearest region's address. It gets it wrong when the resolver is far from the user, such as a public resolver in another country or a corporate resolver at headquarters, so the user is sent to the resolver's region. The EDNS Client Subnet extension helps: resolvers that support it pass a truncated form of the user's IP, so the authoritative server can locate the user more precisely. Latency-based routing can improve on raw geography by using measured network latency instead of distance.

The trap: assuming GeoDNS knows where the user is. It knows where the resolver is, and the two can be on different continents.

**Q (Medium): What is anycast, and why do DNS providers and CDNs use it?**

Answer: Anycast announces the same IP address from many locations; internet routing (BGP) delivers each packet to the nearest location that announces it. For DNS and CDNs, that gives three things at once: low latency, because users reach a nearby site; resilience, because if one site fails, its route is withdrawn and traffic moves to the next nearest within seconds to a minute, without waiting for any TTL; and DDoS absorption, because attack traffic is spread across every site instead of concentrated on one. Its limit is that routing changes can move packets of an existing TCP connection to a different site mid-connection, which is why it suits short exchanges well and needs extra care for long-lived connections.

The trap: confusing anycast with DNS-based steering. Anycast works below DNS, at the routing layer, so it isn't affected by DNS caching.

**Q (Medium): A service resolves its database's hostname once at startup. After a database failover updates the DNS record, the service keeps failing. Why?**

Answer: It's still connecting to the old address. DNS is only consulted when the hostname is resolved, and this service resolved it once and cached the result, either in its own code, in the language runtime's DNS cache (some JVM settings cache forever) or implicitly through long-lived pooled connections. The fix is to respect TTLs in the client, re-resolve when connections fail, and set connection pools to recycle connections periodically and on errors. Database proxies or drivers that are aware of failover avoid the DNS dependency entirely.

The trap: assuming every client re-resolves as soon as the TTL expires. Many don't, and long-lived connections never ask DNS again.

**Q (Low): Why can't you use a CNAME for `example.com` itself, and what do providers do about it?**

Answer: The DNS rules say that a name with a CNAME can't have any other records, but the zone apex must have NS and SOA records, so a CNAME at the apex is not allowed. That's a problem when the site is hosted behind a load balancer or CDN that gives you a name rather than a fixed IP. Providers work around it with ALIAS, ANAME or "CNAME flattening" records: the provider looks up the target name itself and answers with its current IP addresses as A records. A simpler alternative is to redirect `example.com` to `www.example.com`, which can be a normal CNAME.

The trap: pointing the apex at a load balancer's current IP address with an A record. The provider can change that IP, and your site goes down when it does.

## Self-Assessment

- [ ] Trace a lookup from the client through the recursive resolver, root, TLD and authoritative servers, and say which steps are usually cached.
- [ ] Explain how TTLs trade change speed against latency and resilience, and why real failover takes longer than the TTL.
- [ ] Name the main record types and what each is for.
- [ ] Compare GeoDNS, latency-based, weighted and failover routing, and explain how anycast differs from all of them.
- [ ] Explain why DNS round robin isn't real load balancing.
- [ ] List ways DNS can take a healthy system offline, and how to guard against each.

## Links

- **Builds on:** [2.1 What happens when you type a URL](../phase-02-fundamentals/01-what-happens-when-you-type-a-url.md)
- **Deeper in:** [9.7 Multi-region architecture](../phase-09-security-and-operations/07-multi-region-architecture.md)
- **Used in:** [11.8 Web crawler](../phase-11-design-problems/08-web-crawler.md)
- **Next:** [5.3 Load balancer](03-load-balancer.md)
