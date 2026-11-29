"""Readers shared by the parsers of state and county sites that post their own results (R-005).

``pdf`` reads a bounded PDF; ``ballot`` holds a race's ballot candidates and splits a printed
contest into them and its write-ins. Each takes what differs between states (page limits, name
normalizing, whether an unknown name is refused) as arguments or as data in the state's
reviewed contest table, so a state's parser holds only the layout of its own report.
"""
