"""Isolate app data before unittest package imports load app.py."""

from paths import isolate_test_data

isolate_test_data()
