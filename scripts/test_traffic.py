"""Run in the Web image with python -m unittest scripts.test_traffic."""
from datetime import datetime
import unittest

from web_backend.traffic import Binding, Policy, resolve


class PolicyTests(unittest.TestCase):
    def test_week_boundary(self):
        rule = Policy(days=[6],start="22:00",end="06:00")
        for timestamp,expected in [
            ("2026-12-13T21:59",False),("2026-12-13T22:00",True),
            ("2026-12-14T00:00",True),("2026-12-14T05:59",True),
            ("2026-12-14T06:00",False),("2026-12-14T22:00",False)]:
            self.assertEqual(rule.alternate(datetime.fromisoformat(timestamp)),expected)

    def test_manual(self):
        p=Policy(days=[1],start="08:30",end="09:00")
        now=datetime(2026,12,15,8,45)
        self.assertTrue(p.alternate(now))
        p.mode="normal"
        self.assertFalse(p.alternate(now))
        p.mode="alternate"
        self.assertTrue(p.alternate(now.replace(hour=22)))

    def test_binding(self):
        nets={"eth1":{"up":True,"ips":["192.0.2.2"]}}
        rule=Binding(device="eth1",address="192.0.2.2")
        self.assertEqual(resolve(rule,nets),rule.model_dump())
        self.assertTrue(resolve(Binding(device="eth1",address="IPv6"),nets)["invalid"])
        nets["eth1"]["up"]=False
        self.assertTrue(resolve(rule,nets)["invalid"])
        self.assertTrue(resolve(rule,{})["invalid"])
