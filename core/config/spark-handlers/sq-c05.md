# Spark handler: Data Acquisition Spark Handler

Read by `/aspirations-spark` only when sq-c05 fires on a goal; its "Question handlers" table points here. It lives outside the skill so a spark pass loads only the handlers whose question fired.

**sq-c05**: "Does my knowledge tree reference external data sources, systems, files, APIs, or environments that I haven't directly accessed? What would I learn from obtaining that data?"

When sq-c05 fires after goal completion:
1. Bash: world-cat.sh knowledge/tree/_tree.yaml  # scan node summaries for data source references
2. Identify accessible but unaccessed data sources
3. IF found:
   invoke /create-aspiration from-self (Phase B will pick up the data acquisition opportunity)
4. Count sq-c05 as fired (spark-record's `--fired`)
