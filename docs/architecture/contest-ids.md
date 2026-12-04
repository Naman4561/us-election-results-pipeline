# Contest ids

A contest id names one race in one state. It says **what the race is** (the office and the seat),
not who holds it, how it was held or what the votes were. Facts that follow from the id or that
describe how the race was run are fields (`special`, the election date, the contest type), not
more id. The ids are built, read and checked in one place, `election_pipeline/contests.py`.

## Form

```
{STATE}-{LEVEL}-{OFFICE}[-{NUMBER}][-{EXTRAS}]
```

| Slot | Holds |
|---|---|
| `STATE` | two capital letters |
| `LEVEL` | `US` a federal office, `ST` a state office |
| `OFFICE` | a registered office: `SEN`, `HOU`, `GOV` |
| `NUMBER` | what the office's registry entry says, or nothing |
| `EXTRAS` | `S` special, then `R` runoff, each at most once, in that order |

| Contest | Id |
|---|---|
| Governor | `FL-ST-GOV` |
| U.S. Senate, Alaska, regular, Class 2 | `AK-US-SEN-2` |
| U.S. Senate, Florida, special election for a Class 3 seat | `FL-US-SEN-3-S` |
| U.S. House, district 5 of Alabama | `AL-US-HOU-05` |
| U.S. House, Alaska's single seat | `AK-US-HOU-00` |
| U.S. House, Louisiana's district 5 runoff | `LA-US-HOU-05-R` |

## The numbers

* **U.S. Senate: the seat's class (1, 2 or 3).** Article I, Section 3 divides the Senate into three
  classes, so that a third of it is elected every two years: Class 1 in 2024, 2030 ...; Class 2 in
  2026, 2032 ...; Class 3 in 2028, 2034 .... A seat's class never changes, whoever holds it and
  however it was filled; an appointment and a special election fill the rest of the seat's own term.
  Every state has two seats, in two different classes (`config/senate_classes.toml`). Nothing else
  in law numbers seats: "senior" and "junior" are Senate custom and change whenever a Senator
  leaves. The FEC does not number Senate seats either. A class and an election date identify a
  seat across years, so a Class 1 race in 2024 and a Class 3 special in 2026 cannot be mistaken for
  one another. In 2026 a regular Senate election is Class 2, and a special election is for a seat
  in another class, which the election definition says.
* **U.S. House: the district, two digits.** `00` is a state with one seat (at-large). The number is
  the district's number in that election, and a district is the same race whatever its
  boundaries were; showing a historical election on the map it was held under is a matter for
  the map, not the id.
* **Governor: none.**

## Extras

`S` is a special election: a race held to fill the rest of a term. `R` is a runoff: a second round
of a race, whose results are kept beside the first round's. They combine in that order
(`...-S-R`). An extra is a single letter, so a number, which is digits, can never be read as one.
A new extra is registered in `contests.EXTRAS`.

## What the registry refuses

`contests.parse` refuses any id the registry does not allow: an unknown level or office, a
number where there is none or the wrong shape of number, extras out of order or repeated, an id
of the form used before this convention (`FL-SEN`). The loader, the database and the dashboard
read ids through it, so a wrong name fails where it is written.

## Adding an office

An office is one entry in `contests.OFFICES` (its level, its code, and the pattern of its
number) and the parser for its results. Slots for offices that need them are added to the
form in this order, and only for those offices:

```
{STATE}-{LEVEL}-{OFFICE}[-{JURISDICTION}][-{NUMBER}][-{SEAT}][-{EXTRAS}]
```

* `JURISDICTION`: a county, circuit or appeals district, for a sub-state office or court.
* `SEAT`: a letter that tells apart separate races in one district: Idaho's House Seat A and Seat B,
  Washington's Position 1 and 2. A race in which voters pick several candidates in one contest
  (Arizona's two House members per district) is one contest with a number of seats, not several
  ids.
* The contest's type (partisan, nonpartisan, retention) is a field.

Court and local races, state legislatures, other statewide offices, ballot measures and the
presidency are not built yet; the form above is where they will go.

## Before this convention

Until the release that moves to it, ids are `XX-SEN`, `XX-GOV`, `XX-AL`, `XX-NN` and `XX-NN-R`,
which the database enforces (migrations 024, 029 and 032). They carried no level and no class,
so `FL-SEN` was Florida's 2026 special and, in another year, a different seat.
`contests.from_legacy` translates each old id to its new one, given a Senate race's class, and
`tests/test_contests.py` checks that every id the 2026 registry produces has exactly one new id.
