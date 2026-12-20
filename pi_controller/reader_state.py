"""Shared between the UHF read loop and the alarm sync thread."""

from threading import Event

connected = Event()
