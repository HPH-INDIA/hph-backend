"""Notifications: telling whoever has to act next. Each workflow action calls ``services.notify`` once it has
committed; it writes the in-portal notices and queues the emails the spec's notifications table lists."""
