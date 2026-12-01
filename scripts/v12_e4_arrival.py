"""Bounded local HTTP workload with explicit scheduling and outcome accounting."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection, HTTPException
import json
import math
import threading
import time
from urllib.parse import urlsplit


def run(target, rate, count, max_inflight):
    """target(index) returns (loopback URL, optional bearer). Use one connection per worker/origin."""
    if min(rate, count, max_inflight) <= 0:
        raise ValueError('positive rate, count and concurrency required')
    local = threading.local()
    lock = threading.Lock()
    slots = threading.BoundedSemaphore(max_inflight)
    rows = [None] * count
    connections = []
    current = peak = 0

    def call(index, scheduled):
        nonlocal current, peak
        with lock:
            current += 1
            peak = max(current, peak)
        status, size, code = 'NETWORK_ERROR', 0, ''
        sent = time.perf_counter()
        connection = None
        try:
            url, token = target(index)
            dest = urlsplit(url)
            if dest.scheme != 'http' or dest.hostname != '127.0.0.1' or dest.username:
                raise ValueError('benchmark requires loopback HTTP')
            if not hasattr(local, 'origins'):
                local.origins = {}
            if dest.port not in local.origins:
                local.origins[dest.port] = HTTPConnection(dest.hostname, dest.port, timeout=5)
                with lock:
                    connections.append(local.origins[dest.port])
            connection = local.origins[dest.port]
            headers = {'X-Request-Id': '11111111-1111-4111-8111-111111111111'}
            if token:
                headers['Authorization'] = 'Bearer ' + token
            connection.request('GET', dest.path + ('?' + dest.query if dest.query else ''), headers=headers)
            response = connection.getresponse()
            payload = response.read()
            status, size = response.status, len(payload)
            if status >= 400:
                try:
                    code = json.loads(payload).get('code', '')
                except (ValueError, AttributeError):
                    pass
        except (OSError, HTTPException):
            if connection:
                connection.close()
        finally:
            done = time.perf_counter()
            rows[index] = (index, status, code, (done - sent) * 1000, size,
                           sent - started, done - started, (sent - scheduled) * 1000)
            with lock:
                current -= 1
            slots.release()

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=max_inflight) as pool:
        for index in range(count):
            scheduled = started + index / rate
            delay = scheduled - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            if slots.acquire(False):
                pool.submit(call, index, scheduled)
            else:
                rows[index] = (index, 'CLIENT_SHED', '', 0, 0, None, None, None)
    elapsed = time.perf_counter() - started
    for connection in connections:
        connection.close()
    sent_rows = [row for row in rows if row[5] is not None]
    completed = [row[3] for row in rows if isinstance(row[1], int)]
    success = [row[3] for row in rows if row[1] == 200]
    codes = Counter(str(row[1]) + (':' + row[2] if row[2] else '') for row in rows)

    def percentiles(values):
        values = sorted(values)
        return {f'p{p}': values[max(0, math.ceil(len(values) * p / 100) - 1)] if values else None
                for p in (50, 95, 99)}

    send_window = (max(row[5] for row in sent_rows) - min(row[5] for row in sent_rows) + 1 / rate
                   if sent_rows else 1 / rate)
    return rows, {'planned': count, 'sent': len(sent_rows), 'completed': len(completed),
                  'success': len(success), 'plannedRps': rate, 'actualSentRps': len(sent_rows) / send_window,
                  'maxInflight': max_inflight, 'observedPeakInflight': peak, 'counts': dict(codes),
                  'elapsedSeconds': elapsed, 'completedQps': len(completed) / elapsed,
                  'successQps': len(success) / elapsed, 'successLatencyMs': percentiles(success),
                  'completedLatencyMs': percentiles(completed),
                  'dispatchLagMs': percentiles([row[7] for row in sent_rows])}
