"""Non-result line classifier for the P3 engine (plans/P3.md §4.4, FR-2.7, FR-2.11).

Provides classify_admin_line(text, *, region) to tag administrative lines (patient, sample,
footer and similar) so they never become invented result rows.
"""
