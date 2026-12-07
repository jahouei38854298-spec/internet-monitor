#!/usr/bin/env python3

from datetime import date, datetime, timedelta


def gregorian_to_jalali(gy, gm, gd):
    g_days = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]

    gy2 = gy + 1 if gm > 2 else gy

    days = (
        355666
        + 365 * gy
        + (gy2 + 3) // 4
        - (gy2 + 99) // 100
        + (gy2 + 399) // 400
        + gd
        + g_days[gm - 1]
    )

    jy = -1595 + 33 * (days // 12053)
    days %= 12053

    jy += 4 * (days // 1461)
    days %= 1461

    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365

    if days < 186:
        jm = 1 + days // 31
        jd = 1 + days % 31
    else:
        jm = 7 + (days - 186) // 30
        jd = 1 + (days - 186) % 30

    return jy, jm, jd


def jalali_to_gregorian(jy, jm, jd):
    jy += 1595

    days = (
        -355668
        + 365 * jy
        + (jy // 33) * 8
        + ((jy % 33) + 3) // 4
        + jd
    )

    if jm <= 6:
        days += (jm - 1) * 31
    else:
        days += 186 + (jm - 7) * 30

    gy = 400 * (days // 146097)
    days %= 146097

    if days > 36524:
        gy += 100 * ((days - 1) // 36524)
        days = (days - 1) % 36524

        if days >= 365:
            days += 1

    gy += 4 * (days // 1461)
    days %= 1461

    if days > 365:
        gy += (days - 1) // 365
        days = (days - 1) % 365

    gd = days + 1

    leap = (
        gy % 4 == 0
        and (gy % 100 != 0 or gy % 400 == 0)
    )

    month_days = [
        31, 29 if leap else 28, 31, 30, 31, 30,
        31, 31, 30, 31, 30, 31,
    ]

    gm = 1

    while gm <= 12 and gd > month_days[gm - 1]:
        gd -= month_days[gm - 1]
        gm += 1

    return date(gy, gm, gd)


def jalali_month_start(value):
    jy, jm, _ = gregorian_to_jalali(
        value.year, value.month, value.day
    )

    return jalali_to_gregorian(jy, jm, 1)


def previous_jalali_month_start(value):
    jy, jm, _ = gregorian_to_jalali(
        value.year, value.month, value.day
    )

    if jm == 1:
        jy -= 1
        jm = 12
    else:
        jm -= 1

    return jalali_to_gregorian(jy, jm, 1)


def jalali_date_string(value):
    jy, jm, jd = gregorian_to_jalali(
        value.year, value.month, value.day
    )

    return f"{jy:04d}-{jm:02d}-{jd:02d}"


def jalali_month_string(value):
    jy, jm, _ = gregorian_to_jalali(
        value.year, value.month, value.day
    )

    return f"{jy:04d}-{jm:02d}"
