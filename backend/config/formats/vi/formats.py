# Django's Vietnamese locale names no input formats, so its American ones applied: 05/12/2026 was
# read as 12 May. The first of each list is also how a box shows a date and what the calendar
# writes. Django adds the ISO ones itself and takes every other format from its own locale.
DATE_INPUT_FORMATS = ["%d/%m/%Y", "%d-%m-%Y"]
DATETIME_INPUT_FORMATS = [
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
    "%d/%m/%Y",
    "%d-%m-%Y %H:%M:%S",
    "%d-%m-%Y %H:%M",
    "%d-%m-%Y",
]
