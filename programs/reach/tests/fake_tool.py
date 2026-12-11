#!/usr/bin/env python3
"""The stand-ins for ping, getent and ip, used by tests/run_tests.py.

fake_ping, fake_getent and fake_ip each run this in their own name. Each one notes what
it was asked to do, then answers as the test has set up, printing what the real program
prints.

    REACH_TEST_LOG      file to append what each was asked to, one call on a line
    REACH_TEST_ANSWERS  JSON file saying what to answer, under "ping", "getent" and "ip":
        ping    {address: "up", "down", or "refused", when ping is not allowed to send},
                or a list of these, answered in turn with the last one repeating
        getent  {name: [its addresses]}. A name not listed is unknown; one listed as
                "sleep" never answers.
        ip      {address: the line `ip route get` prints for it}. An address not listed
                gets the line under "default", with <address> standing in for it. With no
                default, there is said to be no route to it.
"""

import json
import os
import sys
import time

name, arguments = sys.argv[1], sys.argv[2:]
with open(os.environ["REACH_TEST_LOG"], "a", encoding="utf-8") as log:
    log.write(" ".join([name, *arguments]) + "\n")
with open(os.environ["REACH_TEST_LOG"], encoding="utf-8") as log:
    calls = log.read().splitlines()
with open(os.environ["REACH_TEST_ANSWERS"], encoding="utf-8") as file:
    answers = json.load(file)

if name == "ping":
    count = int(arguments[arguments.index("-c") + 1])
    address = arguments[-1]
    answer = answers["ping"].get(address, "down")
    if isinstance(answer, list):  # answered in turn: count this call among those before it
        so_far = sum(call.endswith(" " + address) for call in calls)
        answer = answer[min(so_far, len(answer)) - 1]
    print(f"PING {address} ({address}) 56(84) bytes of data.")
    if answer == "refused":  # ping is not allowed to send, as on some locked-down systems
        sys.exit(f"{os.path.realpath(sys.argv[0])}: socket: Operation not permitted\n"
                 f"{os.path.realpath(sys.argv[0])}: => missing cap_net_raw+p capability"
                 " or setuid?")
    for n in range(1, count + 1):
        if answer == "up":
            print(f"64 bytes from {address}: icmp_seq={n} ttl=64 time=2.00 ms")
        else:
            print(f"From 192.168.1.20 icmp_seq={n} Destination Host Unreachable")
    lost = 0 if answer == "up" else count
    print(f"\n--- {address} ping statistics ---")
    print(f"{count} packets transmitted, {count - lost} received, {100 * lost // count}%"
          f" packet loss, time {count * 400}ms")
    if not lost:
        print("rtt min/avg/max/mdev = 2.000/2.000/2.000/0.000 ms")
    sys.exit(1 if lost else 0)

if name == "getent":  # getent ahosts <name>
    host = arguments[1]
    addresses = answers["getent"].get(host)
    if addresses == "sleep":
        time.sleep(30)
    for address in addresses or []:
        print(f"{address:<15} STREAM {host}")
        print(f"{address:<15} DGRAM")
        print(f"{address:<15} RAW")
    sys.exit(0 if addresses else 2)

if name == "ip":  # ip route get <address>
    address = arguments[-1]
    line = answers["ip"].get(address, answers["ip"].get("default"))
    if line is None:
        sys.exit("RTNETLINK answers: Network is unreachable")
    print(line.replace("<address>", address))
    print("    cache")
