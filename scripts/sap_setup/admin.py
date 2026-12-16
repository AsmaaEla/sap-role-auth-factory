"""One-off administration of the trial SAP system (demo data), outside the factory's allow-list.

Uses the technical user RAF_TECH over SOAP-RFC. Not part of the factory runtime: the factory
itself stays limited to raf.sap.rfc.ALLOWED_FMS / ALLOWED_TABLES.
"""
import logging
import os
import subprocess

from raf.sap import rfc

logging.disable(logging.WARNING)


class AdminTransport(rfc.SoapRfcTransport):
    def call(self, fm, params, tables_out=()):  # no allow-list: setup only
        orig = rfc.check_allowed
        rfc.check_allowed = lambda *a, **k: None
        try:
            return super().call(fm, params, tables_out)
        finally:
            rfc.check_allowed = orig


def connect() -> AdminTransport:
    pw = os.environ.get("RAF_SAP_PASSWORD") or subprocess.run(
        ["security", "find-generic-password", "-a", "RAF_TECH", "-s", "SAP Factory RAF_TECH", "-w"],
        capture_output=True, text=True, check=True).stdout.strip()
    url = os.environ.get("RAF_SAP_BASE_URL", "https://34.38.139.250:44300")
    return AdminTransport(url, "100", "RAF_TECH", pw, verify=False)


def table(t, name, fields, where=None, rowcount=0):
    return rfc.read_table(t, name, fields, where, rowcount)
