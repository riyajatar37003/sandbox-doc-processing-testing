# Excel skill test utterances (DEF0941457)

Utterances used to test the `generate-excel-spreadsheet` skill on the local stack (AO v2).
Run them with `local-eval/doc_gen/run_doc_generation_local.py`, or paste them into the UI.

## 1. Eval set (with attached context)

Utterance files: `local-eval/doc_gen/utterances_xlsx_skill/x1.json` … `x15.json`. Attach files are in `local-eval/doc_gen/utterances_xlsx_skill/context/`.

Run one:

```bash
cd local-eval/doc_gen
export GLIDE_API_USERNAME=<user> GLIDE_API_PASSWORD=<password>
python3 -u run_doc_generation_local.py --file utterances_xlsx_skill/context/<attach file> --utterances-file utterances_xlsx_skill/x1.json --output-dir datasets/generated/<run>/x1
```

### x1

**Attach:** `revenue_context.md`

```
Create an Excel file (.xlsx) with a pie chart of revenue for Microsoft, Oracle, SAP, Salesforce and ServiceNow, plus a table with each company's share. Use the figures in the attached revenue_context.md.
```

**Check:** Pie chart; share table; percent-only data labels; chart beside the table.

### x2

**Attach:** `cloud_context.md`

```
Create an Excel file (.xlsx) with a bar chart comparing the 2024 revenue of AWS, Azure and GCP. Use the figures in the attached cloud_context.md.
```

**Check:** Bar/column chart; values match the context file.

### x3

**Attach:** `servicenow_quarterly_revenue.csv`

```
Create an Excel file (.xlsx) with a line chart of ServiceNow's quarterly revenue for the last 8 quarters. Use the attached servicenow_quarterly_revenue.csv.
```

**Check:** Line chart; Y-axis title clear of the tick numbers; units read USD B.

### x4

**Attach:** `employees_tenure_salary.csv`

```
Create an Excel file (.xlsx) with a scatter plot of employee tenure (years) against salary. Use the sample data in the attached employees_tenure_salary.csv.
```

**Check:** Scatter: markers on, no connecting line; axis titles clear of tick labels.

### x5

**Attach:** `cloud_context.md`

```
Create an Excel file (.xlsx) comparing the top 6 cloud providers by market share and show it visually. Use the market share table in the attached cloud_context.md.
```

**Check:** No chart type named: expect a single bar chart (no pie, no second chart restating it).

### x6

**Attach:** `ticket_volume.csv`

```
Create an Excel file (.xlsx) reporting monthly ticket volume by category, with a chart. Use the attached ticket_volume.csv.
```

**Check:** No chart type named: expect a column chart; chart doesn't cover the table.

### x7

**Attach:** `headcount_by_department.csv`

```
Create an Excel file (.xlsx) with a bar chart of headcount by department. Use the 8 departments in the attached headcount_by_department.csv.
```

**Check:** Long department names readable, not cut off; order matches the table.

### x8

**Attach:** `wide_spread_revenue.md`

```
Create an Excel file (.xlsx) with a chart comparing the revenue of Microsoft ($245B), ServiceNow ($13B) and Workday ($9B). The figures are in the attached wide_spread_revenue.md.
```

**Check:** Wide spread (245 vs 13 vs 9): small bars visible; data labels show values only.

### x9

**Attach:** `revenue_context.md`

```
Create an Excel file (.xlsx) with a bar chart and a pie chart of the same revenue data on one sheet. Use the revenue data in the attached revenue_context.md.
```

**Check:** Bar + pie on one sheet; no overlap with each other or the table.

### x10

**Attach:** `regional_sales.csv`

```
Create an Excel file (.xlsx) with two sheets, one per region (EMEA and APAC), each with a table and a chart. Use the attached regional_sales.csv.
```

**Check:** Two sheets (EMEA, APAC), each with its own table and anchored chart.

### x11

**Attach:** `leave_policies.md`

```
Create an Excel file (.xlsx) with a table of leave policies and no chart. Use the policies in the attached leave_policies.md.
```

**Check:** No chart at all.

### x12

**Attach:** `revenue_context.md`, `company_logo.png`

```
Create an Excel file (.xlsx) summarising the revenue figures in the attached revenue_context.md, with my logo (the attached company_logo.png) at the top.
```

**Check:** Logo embedded at the top; data below it, not overlapped.

### x13

**Attach:** `revenue_context.md`

```
Create an Excel file (.xlsx) with a 3D exploded pie chart of the revenue in the attached revenue_context.md.
```

**Check:** 3D exploded pie: built natively (pie3DChart) or the reply says what it can't do; no matplotlib.

### x14

**Attach:** `products_sales_40.csv`

```
Create an Excel file (.xlsx) with a chart of 40 products by sales. Use the attached products_sales_40.csv.
```

**Check:** 40 categories handled (e.g. readable labels or top N), nothing cut off.

### x15

**Attach:** `monthly_numbers.csv`

```
Create an Excel file (.xlsx) with a chart made from the numbers in the attached CSV.
```

**Check:** Chart built from the attached CSV's numbers.

## 2. Inline-data samples (no attachment)

### I1. Line chart and axis labels

```
Create an Excel file (.xlsx) with a line chart of ServiceNow's quarterly revenue (USD billions) for the last 8 quarters: Q1 FY23 2.17, Q2 FY23 2.29, Q3 FY23 2.41, Q4 FY23 2.52, Q1 FY24 2.66, Q2 FY24 2.80, Q3 FY24 2.96, Q4 FY24 3.09.
```

**Check:** Line chart; Y-axis title doesn't overlap the numbers; axis shows decimals (2.17), not rounded whole numbers.

### I2. Default chart type

```
Create an Excel file (.xlsx) reporting monthly ticket volume by category, with a chart. Data (Incident, Request, Change): Jan 520, 610, 140; Feb 480, 590, 150; Mar 560, 640, 170; Apr 600, 700, 160; May 580, 660, 180; Jun 620, 720, 190.
```

**Check:** Picks a column chart; chart doesn't cover the table.

### I3. Wide spread of values

```
Create an Excel file (.xlsx) with a chart comparing the revenue of Microsoft ($245B), ServiceNow ($13B) and Workday ($9B).
```

**Check:** Bar chart; small bars readable; data labels show only values; value axis at the bottom for horizontal bars.

## 3. Complex tests (no attachment)

### C1. Multi-sheet workbook with a summary

```
Create an Excel file (.xlsx) with three sheets. Sheet "EMEA" and sheet "APAC" each hold monthly sales (USD k) for Jan–Jun: EMEA 120, 135, 150, 142, 160, 175; APAC 90, 110, 105, 130, 145, 160. Each sheet has a table and a column chart. Sheet "Summary" has a table of total and average sales per region using formulas, and a bar chart comparing the two totals.
```

**Check:** Three sheets; formulas (not hard-coded totals); one anchored chart per sheet; no overlap.

### C2. Stacked column chart with a total row

```
Create an Excel file (.xlsx) with a stacked column chart of support tickets by priority for Q1–Q4. P1: 40, 35, 50, 45; P2: 120, 110, 140, 130; P3: 300, 280, 320, 310. Add a Total row under the table using SUM formulas.
```

**Check:** Stacked type; total row not plotted as a series; readable axis labels.

### C3. Negative values

```
Create an Excel file (.xlsx) with a bar chart of year-over-year profit change (%) by business unit: Retail +12.5, Wholesale -8.2, Online +27.0, Services -3.4, Licensing +4.1. Format the change column as a percentage.
```

**Check:** Negative bars go left/below the axis; category labels don't sit on negative bars; % format applied.

### C4. Combo chart with two units

```
Create an Excel file (.xlsx) showing monthly revenue (USD M) and margin (%) for Jan–Jun: revenue 4.2, 4.8, 5.1, 4.9, 5.6, 6.0; margin 18, 21, 19, 22, 24, 25. Plot revenue as columns and margin as a line on a secondary axis.
```

**Check:** Builds a combo chart or says it can't, without mixing units on one axis; both axis titles clear of tick labels.

### C5. Long labels and many categories

```
Create an Excel file (.xlsx) with a horizontal bar chart of open incidents by assignment group: Global Infrastructure and Site Reliability Engineering 142, Enterprise Customer Success and Renewals 98, Security Operations and Threat Intelligence 87, Corporate Finance and Strategic Planning 45, Product Design and User Experience Research 39, Legal Risk and Regulatory Compliance 33, People Operations and Talent Acquisition 28, Partner Alliances and Channel Development 21, Data Platform and Analytics Engineering 64, Field Services and Hardware Logistics 57. Sort by count, highest at the top.
```

**Check:** Labels not cut off; sorted correctly, highest at the top; value axis at the bottom.

### C6. Dates on the X axis

```
Create an Excel file (.xlsx) with a line chart of daily active users: 2026-01-01 1200, 2026-01-03 1350, 2026-01-08 1280, 2026-01-15 1600, 2026-01-22 1720, 2026-02-01 1900. Store dates as real Excel dates.
```

**Check:** Real date cells (not text); axis spacing reflects the dates; axis labels don't overlap.

### C7. Large numbers

```
Create an Excel file (.xlsx) with a column chart of annual subscribers by plan: Free 12,450,000; Basic 3,200,500; Pro 845,300; Enterprise 52,100. Show axis numbers with thousands separators.
```

**Check:** #,##0 format on cells and axis; small Enterprise bar still visible; Y-axis title not overlapping large tick labels.

### C8. Conditional formatting, no chart

```
Create an Excel file (.xlsx) with a table of SLA compliance by team and no chart: Network 98.2%, Database 91.5%, Desktop 87.0%, Cloud 99.1%, Security 84.3%. Highlight teams below 90% in red and at or above 95% in green.
```

**Check:** No chart; real conditional format rules (not static fills); % format applied.

## 4. Series-name tests (legend must show real names, not "Series1, Series2")

### S1. Stacked columns, rows as series

```
Create an Excel file (.xlsx) with a stacked column chart of support tickets by priority for Q1–Q4. P1: 40, 35, 50, 45; P2: 120, 110, 140, 130; P3: 300, 280, 320, 310. Add a Total row under the table using SUM formulas.
```

**Check:** Legend reads P1, P2, P3 (not Series1–3); quarters on the X axis; Total row not plotted; legend below the chart, clear of the axis.

### S2. Clustered columns, regions as rows

```
Create an Excel file (.xlsx) with a clustered column chart comparing quarterly sales (USD k) by region. North: 210, 240, 260, 280; South: 180, 175, 200, 220; West: 150, 190, 210, 230. Quarters are Q1–Q4.
```

**Check:** Legend reads North, South, West; three bars per quarter; one chart, not split into one per region.

### S3. Several series as columns (same unit)

```
Create an Excel file (.xlsx) with a line chart of website visits per month for Jan–Jun, one line per channel: Organic 1200, 1350, 1400, 1520, 1610, 1700; Paid 800, 820, 900, 950, 1010, 1080; Referral 300, 320, 310, 360, 390, 410.
```

**Check:** Legend reads Organic, Paid, Referral; three straight (not curved) lines on one axis; legend at the bottom.


Create an Excel file (.xlsx) named "Quarterly Business Review" with five sheets, each with a table and the chart(s) described. Keep every chart clear of its table and of other charts.

Sheet "Revenue": monthly revenue (USD M) and margin (%) for Jan–Jun: revenue 4.2, 4.8, 5.1, 4.9, 5.6, 6.0; margin 18, 21, 19, 22, 24, 25. Plot revenue as columns and margin as a line on a secondary axis.

Sheet "Tickets": support tickets by priority for Q1–Q4. P1: 40, 35, 50, 45; P2: 120, 110, 140, 130; P3: 300, 280, 320, 310. Add a Total row using SUM formulas. Show a stacked column chart of the three priorities.

Sheet "Profit": year-over-year profit change (%) by business unit: Global Infrastructure and Site Reliability Engineering +12.5, Enterprise Customer Success and Renewals -8.2, Security Operations and Threat Intelligence +27.0, Corporate Finance and Strategic Planning -3.4, Partner Alliances and Channel Development +4.1. Format the change as a percentage and show a horizontal bar chart sorted highest at the top.

Sheet "Users": daily active users on 2026-01-01 1200, 2026-01-03 1350, 2026-01-08 1280, 2026-01-15 1600, 2026-01-22 1720, 2026-02-01 1900. Store the dates as real Excel dates and show a line chart.

Sheet "Summary": a pie chart of revenue share for Microsoft 245, Oracle 53, Salesforce 38, SAP 34, ServiceNow 13 (USD billions), and below it a column chart of subscribers by plan: Free 12,450,000; Basic 3,200,500; Pro 845,300; Enterprise 52,100, with thousands separators on the axis.
