"""Report exhibits: charts and tables built from a run's approved stages (docs/design/report-exhibits.md).

* :mod:`erw.exhibits.data` gathers what the charts read (approved Stage 2-5 payloads, Street data,
  uploaded broker views, optional price history) into one :class:`ReportData`.
* :mod:`erw.exhibits.catalog` is the chart library: every chart declares the data it needs and is offered
  only when that data exists and applies to the company.
* :mod:`erw.exhibits.report` places exhibits in the Stage 6 report: numbering, references, suggestions.
* :mod:`erw.exhibits.render` turns figures into PNG images (kaleido) for the PDF export.
"""
