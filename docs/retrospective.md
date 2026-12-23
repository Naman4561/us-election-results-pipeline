# Project Retrospective

## Motivation

Ahead of the 2026 U.S. midterm elections, I wanted to combine my interest in elections with my background in data science and develop an end-to-end data engineering project.

I was interested in understanding how election results were actually reported and how that information made its way from election authorities to the dashboards used by the public.

One of my initial assumptions was that relying on a third-party data provider would introduce additional latency between when election authorities published results and when those results became available to users. I wanted to explore what I could accomplish by collecting results directly from the original sources.

While I never formally benchmarked that assumption against existing providers, the engineering challenge itself was enough to interest me.

I saw this as an opportunity to develop my skills in data engineering, database management, cloud infrastructure and application development while building something I would personally use.

## Establishing the scope

The long-term goal was always nationwide coverage. However, with only a few days remaining before Election Day, I knew that achieving complete coverage by November 3 was unrealistic.

I deliberately chose North Carolina as the minimum viable product (MVP). My first priority was to establish a fully functional pipeline for one state, from collecting official results to displaying them on a publicly accessible dashboard.

Once that was working, I could expand to additional states and prioritize competitive Senate and House races as time permitted.

This meant accepting limited coverage on Election Day in exchange for having a functioning system that I could actually use.

The project was designed with expansion in mind from the beginning, although the architecture would continue to evolve considerably as the scope expanded.

## Building the pipeline

North Carolina provided a good starting point. Its downloadable precinct-level results allowed me to develop each stage of the pipeline, from collecting and archiving raw files to aggregating county-level results and publishing them to the dashboard.

I used Python for data collection and parsing, PostgreSQL for storage, and dbt for transformations and data validation. The dashboard was built using FastAPI and JavaScript, and the application was deployed on AWS Lightsail using Docker.

Each collected file was archived before processing, allowing previous versions of the data to be retained even as election authorities updated their results.

I also established a separation between processing and publication. New results had to complete the required transformations and validation checks before becoming available to the dashboard. If an update failed, the previous successfully validated publication remained available.

As I expanded beyond North Carolina, I quickly realized how much of the project would revolve around accommodating differences between individual election reporting systems.

## What I underestimated

### The complexity of collecting election data

I initially expected most states to provide reasonably structured election results through downloadable files or APIs.

In practice, the available formats ranged from structured JSON responses and spreadsheets to HTML tables, PDFs and scanned documents. Several reporting systems also restricted automated access.

Even when two states provided similar file formats, their reporting methodologies could differ significantly.

Some of the more interesting challenges included the following.

- **New York** required aggregating votes for candidates appearing on multiple party lines.
- **Alaska** required additional processing to represent individual rounds of ranked-choice voting.
- **Mississippi** required collecting and reconciling reports from individual counties due to the absence of a centralized election-night results feed.
- **Louisiana** required supporting multiple elections associated with the same congressional district due to its runoff system.
- **Wisconsin** required a combination of automated collection, manually downloaded documents and reviewed results from scanned reports.

Ultimately, 37 states were configured for automated HTTP collection, while 13 required manual file imports. Some automatically collected states also required manual intervention at the county level.

Maintaining nationwide coverage required flexibility in how data was collected while preserving consistency in how it was processed and validated.

### Data accuracy and completeness

Successfully downloading and parsing a file provided limited assurance that the resulting data was accurate.

A reporting system could return an outdated file, omit a race, change its reporting format or publish incomplete results. A missing value could represent an unreported vote count, while an explicit zero represented a valid result.

As these situations arose, I introduced additional validation throughout the pipeline, including:

- Checking expected races, candidates and geographic reporting units.
- Reconciling candidate totals with reported race totals.
- Comparing county-level aggregates against statewide results where available.
- Validating vote totals across different voting methods.
- Preventing older results from replacing newer publications.
- Distinguishing unofficial results from certified results.
- Preserving previous publications when an update failed validation.

These checks became increasingly important as the number of independently maintained data sources grew.

## Election Day

Election Day was the first opportunity to see how the system performed in a production environment with live election results.

Going into the evening, I knew coverage would be limited. My primary objective was to have a functioning pipeline for the races I had initially prioritized and to understand how the system would respond as election authorities began publishing results.

In that regard, the project met my expectations. I was able to use my own dashboard to follow several of the races I was interested in and watch results progress throughout the evening.

One of the most valuable aspects of Election Day was experiencing the operational challenges that came with maintaining a live application. Some reporting systems behaved differently once results became available, requiring me to investigate issues, modify existing implementations and deploy changes while the system was running.

Two examples in particular highlighted the importance of ongoing maintenance.

### Kentucky

Kentucky's reporting system initially provided data that I could collect and parse. However, during Election Day, requests began timing out and eventually returned a firewall response blocking automated access.

The existing retry logic could handle temporary network failures, but it could not resolve restrictions imposed by the source itself.

I eventually incorporated a manual import process that allowed official files to pass through the same parsing, validation and publication stages as automatically collected data.

This experience reinforced the importance of supporting alternative collection methods and isolating failures between individual sources.

### Texas

Texas presented a different problem. The original reporting page was returning outdated or blank results while updated vote counts were available through another official reporting endpoint.

I identified the underlying Civix JSON response and replaced the original collection and parsing approach.

Because the downstream pipeline already used a standardized data structure, I was able to accommodate the new source without changing the database schema or dashboard layout.

This also exposed a limitation in monitoring. A successful HTTP response and parsing operation could still produce outdated information. Monitoring the freshness and content of the data was just as important as monitoring whether the collection job completed.

### Reflecting on the initial deployment

One of my main takeaways from Election Day was how much of maintaining a production system happens after deployment.

Even with preparation and testing, there were situations that I could only identify once the system began processing live election results. Being responsible for investigating those issues, implementing fixes and ensuring that existing functionality remained operational was exactly the kind of experience I wanted to gain from this project.

I was particularly satisfied with the decision to prioritize a functioning pipeline for a smaller number of races. It allowed me to use the application as intended while identifying improvements that would help support future expansion.

Although nationwide coverage was always the long-term goal, seeing the system work on Election Day gave me the confidence and motivation to continue developing it. Over the following weeks, I made achieving coverage across all 50 states my primary objective.

## Expanding to all 50 states

A significant portion of the engineering work took place after Election Day.

States continued updating their results, processing outstanding ballots, conducting canvasses and certifying elections. Some replaced their election-night reporting systems with entirely different formats for certified results.

Meanwhile, I continued expanding the project's coverage and improving the underlying architecture.

Although the original implementation supported expansion, certain components became increasingly difficult to maintain as additional states were introduced. State-specific database structures, transformation logic and configuration created opportunities for duplicated code and inconsistent behavior.

One of the larger architectural changes involved consolidating these components into shared database tables and dbt models. Individual reporting requirements were increasingly defined through configuration, while state-specific parsers continued to accommodate differences in source formats.

This made it easier to introduce additional states, maintain consistent validation standards and implement changes across the entire pipeline.

By December, the project had expanded to cover all 50 states and over 500 congressional and gubernatorial races.

## Historical data and reproducibility

One of the most valuable decisions I made early in the project was preserving the original source files.

As reporting systems changed, retaining historical files allowed me to investigate discrepancies, test updated parsing logic and reproduce previously published results.

Texas provided a useful example of why this mattered.

When migrating its historical results to the newer source structure, two early snapshots still depended on the original HTML reporting format. One contained the first votes collected on election night.

By restoring support for the historical format, I was able to preserve all 80 archived Texas snapshots under the updated system.

I also implemented automated reproduction checks to verify that published results could be recreated from their underlying source data and identify discrepancies introduced by subsequent code changes.

This became particularly important as the project underwent architectural changes while retaining previously collected results.

## AI-assisted development and engineering ownership

One of the additional learning opportunities this project provided was developing an understanding of how to effectively incorporate AI into the software development lifecycle.

I was initially hesitant to use AI extensively, particularly because one of my primary goals was to develop my own technical skills. However, I quickly recognized its ability to accelerate development, implement changes and help explore different approaches to engineering problems.

As development progressed, I became increasingly interested in understanding how I could leverage these capabilities to build a complete product while maintaining ownership of the underlying engineering decisions.

My approach centered around three responsibilities.

### Engineering decisions

I established the project's objectives, defined its requirements, selected the technologies, determined development priorities and made the architectural decisions throughout the project.

AI helped me explore potential solutions, evaluate tradeoffs and identify considerations I may have overlooked. I remained responsible for determining which approaches were appropriate given the project's requirements, constraints and long-term objectives.

As the project expanded, this required continually evaluating whether existing implementations remained suitable and identifying when fundamental architectural changes were necessary.

### AI-assisted implementation

AI played a substantial role in generating code, implementing functionality, troubleshooting issues and developing automated tests.

My role involved translating project requirements into technical specifications, directing implementation, reviewing generated code and verifying that changes produced the intended behavior.

The speed at which AI could generate code made it particularly important to establish safeguards throughout the development process.

- Reviewing generated code and understanding how it interacted with existing components.
- Comparing processed results against original election data.
- Implementing automated tests and regression checks.
- Validating changes before deploying them to production.
- Maintaining documentation and standardized interfaces to support future development.

I also made maintainability an explicit consideration. I wanted the codebase to remain understandable, reproducible and independently maintainable without requiring continued access to an AI development tool.

### Operational ownership

I remained responsible for deploying, monitoring and maintaining the application throughout its operation.

When reporting systems changed, collection jobs failed or unexpected results appeared, I had to investigate the underlying issue, evaluate potential solutions, verify the proposed changes and determine when they were ready for deployment.

This required an understanding of the entire system, including the individual data sources, database structures, transformation logic, application architecture and cloud infrastructure.

The experience reinforced how important that understanding is when working with AI-generated code, particularly when changes can affect a live application and the accuracy of publicly available information.

### Maintaining independence from AI

While AI was heavily involved in development, the deployed application operates independently of AI.

Data collection, parsing, transformation, validation and publication are performed through deterministic code and explicitly defined rules. The application does not rely on AI models to generate, interpret, estimate or validate election results.

This was an important design consideration given the nature of the data and the need for accuracy, transparency and reproducibility.

### What I learned about working with AI

This project significantly changed my perspective on AI-assisted development.

I learned how to leverage AI to accelerate implementation, adapt to unfamiliar technologies and manage a project of a scale that would have been considerably more difficult to complete within the same timeframe.

I also developed a greater appreciation for the importance of clearly defining requirements, evaluating proposed solutions, reviewing implementation details and independently validating outcomes.

As AI development tools continue to evolve, I believe the ability to effectively incorporate them into an engineering workflow while maintaining technical understanding, accountability and control over the final product will become an increasingly valuable skill.

## What worked well

### Prioritizing a functional minimum viable product

Starting with North Carolina allowed me to validate the entire pipeline before expanding its coverage. It also gave me a functioning application to use on Election Day despite the limited development timeline.

### Preserving original source data

Maintaining historical archives allowed me to revisit previous results, investigate discrepancies and accommodate changes in reporting formats without depending on election authorities continuing to host earlier versions of their files.

### Standardizing downstream processing

A shared data structure allowed significantly different reporting systems to work with the same database, transformation models and dashboard. Centralizing these components also reduced the maintenance required as the project expanded.

### Automated testing

The project grew to include over 1,000 automated tests covering parsing, database operations, publication logic and dashboard behavior.

Many tests originated from actual issues encountered during development. Turning those issues into regression tests helped prevent subsequent changes from reintroducing previously resolved problems.

Automated testing became particularly valuable during larger architectural changes and when reviewing AI-generated implementations.

### Operating a deployed application

Deploying the project introduced responsibilities that I had not encountered to the same extent in previous analytical projects.

I had to consider scheduling, resource utilization, database backups, monitoring, recovery, software releases and infrastructure costs alongside application development.

Operating and maintaining the system was one of the most valuable learning experiences of the project.

## What I would do differently

### Begin development earlier

Starting several months before an election would provide more time to investigate reporting systems, evaluate historical data, test alternative collection methods and identify potential access restrictions.

It would also allow more extensive testing of the deployed infrastructure before Election Day.

### Establish a centralized architecture earlier

Although the project was designed to expand, I underestimated how quickly maintaining state-specific implementations would become complicated.

With the experience gained from this project, I would establish shared database structures, transformation models and configuration standards earlier in development while retaining the same incremental rollout strategy.

### Measure performance more deliberately

One of my original motivations was the assumption that collecting results directly from election authorities could reduce reporting latency.

I would have liked to formally evaluate that assumption by comparing the availability of results across original sources, my dashboard and existing election reporting platforms.

I would also place greater emphasis on collecting operational metrics such as:

- Data freshness and end-to-end processing latency.
- Collection and publication success rates.
- Infrastructure availability.
- Recovery times following failures.
- Infrastructure costs.

These measurements would provide a more quantitative assessment of the project's performance and identify where further improvements would have the greatest impact.

### Allocate more time to analysis

One of my original interests in collecting election data was the opportunity to analyze voting patterns and understand changes in electoral outcomes.

Establishing and maintaining nationwide coverage consumed a considerable portion of the project's development time.

With the underlying infrastructure established, I would like to spend more time exploring geographic voting shifts, turnout, historical comparisons and the relationship between socioeconomic conditions and election results.

## Final thoughts

I started this project because I wanted to understand how election results were reported and challenge myself to build a system that could collect and display them independently.

What I found particularly valuable was having the opportunity to develop, deploy and maintain an application with a real deadline and external dependencies that were outside my control.

Election Day allowed me to experience the importance of monitoring, troubleshooting and maintaining a production system. The weeks that followed gave me the opportunity to apply those lessons as I expanded coverage, improved the underlying architecture and addressed additional reporting challenges.

The project also gave me the opportunity to adapt to emerging technologies and develop an approach to AI-assisted engineering that balances development speed with technical understanding, verification and accountability.

I am proud of how the project progressed from a working implementation for a single state to a nationwide pipeline supporting over 500 races.

Ultimately, I wanted to develop my technical skills through a project that I found genuinely interesting and would personally use. Being able to follow election results through my own application while gaining experience across the entire data engineering lifecycle made this a particularly rewarding project.
