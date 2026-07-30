# Check-level status values
PASS    = "PASS"
FAIL    = "FAIL"
NA      = "NA"

# Ticket/API evaluation statuses
SUCCESS = "Success"
FAILURE = "Failure"

# Hex colour codes shared across report and email rendering (no # prefix)
BLUE_HEADER = "2F5496"
GREEN_PASS  = "C6EFCE"
RED_FAIL    = "FFC7CE"
YELLOW_WARN = "FFEB9C"

# Grade → shared hex colour; drives both openpyxl fills and CSS styles
GRADE_COLOUR: dict[str, str] = {
    "A": GREEN_PASS,
    "B": GREEN_PASS,
    "C": YELLOW_WARN,
    "D": RED_FAIL,
    "F": RED_FAIL,
}

# Grade → display label
GRADE_LABELS: dict[str, str] = {
    "A": "Excellent",
    "B": "Good",
    "C": "Average",
    "D": "Needs Improvement",
    "F": "Poor",
}
