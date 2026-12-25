"""Read-only media socket snapshots. Never export peer addresses or process details."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import subprocess

from station import ssh
from device import RunError

# Run only the following section on each host.
REMOTE = r"""
import ipaddress
import json
from pathlib import Path
import re
import subprocess
import sys
import time


def metrics(line, pid, home, basic):
    if not re.search(r'\bpid=' + str(pid) + r',', line):
        return None
    cols = line.split()
    if len(cols) < 6 or cols[0] != 'ESTAB':
        return None
    local = cols[3].rsplit(':', 1)[1]
    host, port = cols[4].rsplit(':', 1)
    if local == '31935':
        name = 'from_shield' if home else 'ingest'
    elif home and port == '31935':
        name = 'to_lg1'
    elif not home and port in ('443', '4433', '1935'):
        addr = ipaddress.ip_address(host.strip('[]'))
        if not (addr.is_global and not addr.is_multicast):
            return None
        # Only identify the provider when the two ports are unambiguous.
        name = {'443':'youtube', '1935':'zap'}.get(port,'tls') if basic else 'tls'
    else:
        return None
    result = dict(path=name, recv_q=int(cols[1]), send_q=int(cols[2]))
    cc = re.search(r'\b(bbr|cubic|reno)\b', line)
    result['cc'] = cc[1] if cc else 'other'
    for field in ('rtt','cwnd','notsent','bytes_acked','bytes_received','bytes_retrans','rcv_ooopack'):
        match = re.search(r'\b'+field+r':(\d+(?:\.\d+)?)',line)
        if match:
            result[field] = float(match[1]) if field=='rtt' else int(match[1])
    return result


def sample(role):
    home = role == 'home'
    unit = 'lightning-goats-' + ('passage' if home else 'relay') + '.service'
    pid = int(subprocess.check_output(['systemctl','show',unit,'-p','MainPID','--value']))
    if pid <= 0:
        raise ValueError('Media service unavailable')
    report = {'default':Path('/proc/sys/net/ipv4/tcp_congestion_control').read_text().strip(),
              'sockets':[], 'time':int(time.time())}
    basic = False
    if not home:
        health = json.loads((Path.home()/'.lightning-goats-shield/private-lg1/health.json').read_text())
        if not 0 <= time.time()-health['observed_at'] < 15:
            raise ValueError('Stale health')
        outputs = health.get('outputs',{})
        basic = outputs.get('zap',{}).get('tls') is False and outputs.get('youtube',{}).get('tls') is True
        report['outputs'] = {k:{f:v[f] for f in ('connections','failures','sent_bytes','recent_send','connected',
                                                    'queue_level','unsent_bytes','user_timeout')
                                if type(v.get(f)) in (int,bool)} for k,v in outputs.items() if k in ('youtube','zap')}
    filters = '( sport = :31935 or dport = :31935' + ('' if home else ' or dport = :1935 or dport = :443 or dport = :4433') + ' )'
    raw = subprocess.check_output(['ss','-HntipO', filters], text=True)
    for line in raw.splitlines():
        entry = metrics(line,pid,home,basic)
        if entry:
            report['sockets'].append(entry)
    return report
"""


def read(role, count):
    body = REMOTE + '\nfor i in range(int(sys.argv[2])):\n print(json.dumps(sample(sys.argv[1])))\n if i + 1 < int(sys.argv[2]):time.sleep(2)'
    result = subprocess.run(ssh(role, ['python3','-IB','-c',body,role,str(count)]),
                            capture_output=True, timeout=20+3*count)
    if result.returncode:
        raise RunError(f"Could not read {role} socket counters")
    return [json.loads(line) for line in result.stdout.splitlines()]


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples', type=int, default=1, choices=range(1, 91), metavar='1..90')
    args = parser.parse_args()
    with ThreadPoolExecutor(max_workers=2) as pool:
        roles = ('home','lg1')
        print(json.dumps(dict(zip(roles, pool.map(lambda r: read(r,args.samples),roles))),indent=2))
