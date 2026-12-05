#!/usr/bin/env python3
"""Discover readable source vehicles without placing credentials in arguments or logs."""
import argparse
import json
import re
import sys
import threading
import urllib.error
import urllib.request

VIN = re.compile(r'[A-HJ-NPR-Z0-9]{17}')
TOPIC = re.compile(r'teslamate/cars/([0-9]+)/(state|battery_level|display_name)')


class DisabledRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def tessie(token, base):
    if not token or any(char.isspace() for char in token):
        raise ValueError('Enter a Tessie API token without spaces.')
    request = urllib.request.Request(base.rstrip('/') + '/vehicles', headers={
        'Authorization': f'Bearer {token}', 'Accept': 'application/json'})
    try:
        with urllib.request.build_opener(DisabledRedirects()).open(request, timeout=12) as response:
            data = json.loads(response.read(1_000_001))
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise ValueError('Tessie rejected the token. Check it in your Tessie account.') from None
        raise ValueError(f'Tessie returned HTTP {exc.code}. Try again when the service is available.') from None
    if isinstance(data, dict):
        data = next((data[key] for key in ('vehicles', 'results', 'response', 'data')
                     if key in data), [])
    if isinstance(data, dict):
        data = list(data.values())
    vins = sorted({item['vin'].upper() for item in data if isinstance(item, dict)
                   and isinstance(item.get('vin'), str) and VIN.fullmatch(item['vin'].upper())}) if isinstance(data, list) else []
    if not vins:
        raise ValueError('No vehicles were returned for this Tessie account.')
    return vins


def teslamate(host, port, user, password, tls, wait=8):
    import paho.mqtt.client as mqtt

    observed = set()
    wake = threading.Event()
    errors = []
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    if user:
        client.username_pw_set(user, password)
    if tls:
        client.tls_set()

    def connected(client, userdata, flags, reason, properties):
        if reason.is_failure:
            errors.append('The MQTT broker refused login. Check its username, password and permissions.')
            wake.set()
        else:
            client.subscribe([(f'teslamate/cars/+/{leaf}', 0)
                              for leaf in ('state', 'battery_level', 'display_name')])

    def subscribed(client, userdata, mid, reasons, properties):
        if all(code.is_failure for code in reasons):
            errors.append('The broker denied access to TeslaMate vehicle topics.')
            wake.set()

    def message(client, userdata, event):
        match = TOPIC.fullmatch(event.topic)
        if match and event.payload:
            observed.add(match[1])

    client.on_connect = connected
    client.on_subscribe = subscribed
    client.on_message = message
    try:
        client.connect(host, port, keepalive=15)
    except OSError:
        raise ValueError('MQTT connection failed. Check the address, port and TLS setting.') from None
    client.loop_start()
    try:
        wake.wait(wait)
    finally:
        client.disconnect()
        client.loop_stop()
    if errors:
        raise ValueError(errors[0])
    if not observed:
        raise ValueError('No TeslaMate vehicle topics arrived. Check TeslaMate, its retained messages and broker permissions.')
    return sorted(observed, key=int)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', choices=('tessie', 'mqtt'))
    args = parser.parse_args()
    fields = [part.decode() for part in sys.stdin.buffer.read(32768).split(b'\0')]
    try:
        if args.source == 'tessie':
            vehicles = tessie(fields[0], 'https://api.tessie.com')
        else:
            host, port, user, secret, tls = fields[:5]
            vehicles = teslamate(host, int(port), user, secret, tls == 'true')
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (OSError, ImportError, TypeError):
        print('Source could not be checked. Check network connectivity and dependencies.', file=sys.stderr)
        return 1
    print('\n'.join(vehicles))
    return 0


if __name__ == '__main__':
    sys.exit(main())
