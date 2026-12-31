#!/usr/bin/env python3
import env
import cos
from agent import hooks

if __name__ == "__main__":
    hooks.permission_request(lambda: cos.desk.chat(env.TOPIC), env.TOPIC)
