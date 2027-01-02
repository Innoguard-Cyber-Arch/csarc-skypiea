# Changelog

## v0.9.0

### Breaking changes

- feat(service)!: verify the Cloudflare Access token (#261) (3aa1ff4)

### Features

- feat(gui): show a setup page on the first run instead of an error (#215) (#219) (90b3286)
- feat(store): route files to the stores that accept their level (#216) (#221) (7b93bc5)
- feat(service): add a read-only serve command that starts only with a gateway key (#224) (#228) (8b6260e)
- feat(service): decide what a user may see with one visibility rule (#225) (#229) (15b9afd)
- feat(service): record every original served or refused in a hash chain (#231) (#232) (f9f288a)
- feat(service): update the served content from main and mark it stale on failure (#234) (#235) (ff402ac)
- feat(service): limit the rate, concurrency, size and daily originals per user (#237) (#238) (3cda25b)
- feat(service): add the deployment notes and log and cookie checks (#241) (#242) (907257d)
- feat(service): trusted-header identity for the login service (#240) (0cf4862)
- feat(service): answer with the cards, notes and islands a user may see (#243) (#249) (1744d44)
- feat(service): provide originals by digest, audit first (#244) (#250) (d8efd3e)
- feat(service): serve a read-only front end for signed-in users (#245) (#251) (7bcd4f7)
- feat(demo): preview, pack, check and publish the public demo (#257) (2792cad)
- feat(service): run the login service in a container (#259) (df1d31b)

### Bug fixes

- fix(service): enforce the role ceilings decided for D1 (#255) (239e967)
- fix(service): tighten content validation and request checks (#258) (2ffc4f2)
- fix: tighten publication checks and download defaults (#260) (bd82c96)

### Other changes

- docs(adr): align the research-islands ADR with Milestone 10 (#214) (d4ce608)
- chore(ci): move to template v0.139.0 (#220) (ca672d3)
- docs(adr): plan the hosted service as tasks with a threat model (#218) (#222) (dc264bc)
- docs(adr): record the owner's answers to the login service decisions (#226) (#227) (bdd429f)
- chore(template): move to base version v0.140.0 (#230) (cfa9c38)
- chore(template): set the audit baseline (#233) (24609ca)
- chore(template): refresh csarc_config.py from v0.140.0 (#236) (8245a68)
- chore(template): move the audit baseline (#239) (241ac3a)
- docs(service): add the trusted-header identity to the deployment notes (#247) (#248) (2102890)
- chore(deps): Bump astral-sh/setup-uv from 10.3.0 to 10.4.2 (#200) (9acd344)
- chore(deps-dev): Bump pypdf from 7.4.1 to 7.4.2 in the routine-updates group across 1 directory (#201) (eaea17a)
- docs(service): record the D2 decision, WARP-only access (#252) (#253) (a456b08)
- chore(deps): Bump github/codeql-action init and analyze from 4.37.9 to 4.39.7 (#198) (9794804)
- docs(adr): design publication of the static public demo (#254) (8387566)
- docs(adr): serve the public demo from a static-only Worker (#256) (02b99ba)
- docs(adr): publish the demo behind login (#262) (bc93f0b)
- docs(adr): record the demo audience and accepted risks (#263) (bc14225)
- test(service): add the acceptance checklist and check script (#264) (1f2ca14)
- test(demo): check that the demo needs a login (#265) (55294f7)
- docs(adr): accept the public demo publication decision (#266) (e8df61d)
- test(service): add invented content for the acceptance run (#267) (192a91c)
- chore(template): move to base version v0.141.0 (#268) (b3688ff)
