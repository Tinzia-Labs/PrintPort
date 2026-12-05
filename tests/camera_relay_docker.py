"""Optional Docker integration: synthetic H264 through private go2rtc to MJPEG.

Run locally: docker build -t printport-camera:dev deploy/camera &&
  PRINTPORT_TEST_CAMERA_IMAGE=printport-camera:dev python3 tests/camera_relay_docker.py. It contacts no printer.
"""
import os
import subprocess
import tempfile
import time
from pathlib import Path

# The packaged relay (deploy/camera/Dockerfile) by default; set PRINTPORT_TEST_CAMERA_IMAGE to test another build.
IMAGE = os.environ.get('PRINTPORT_TEST_CAMERA_IMAGE', 'ghcr.io/tinzia-labs/printport-camera:0.9.0-beta.1')


def run(*args, **kwargs):
    return subprocess.run(['docker', *args], check=True, **kwargs)


def main():
    with tempfile.TemporaryDirectory(prefix='printport-camera-fixture-') as directory:
        config = Path(directory) / 'go2rtc.yaml'
        config.write_text('''api:\n  listen: 127.0.0.1:1984\nrtsp:\n  listen: 127.0.0.1:8554\nwebrtc:\n  listen: ""\nstreams:\n  printer:\n    - ffmpeg:/data/fixture.mp4#video=copy\n    - ffmpeg:printer#video=mjpeg\n''')
        run('run', '--rm', '--network', 'none', '--user', f'{os.getuid()}:{os.getgid()}', '-v', f'{directory}:/data',
            '--entrypoint',
            'ffmpeg', IMAGE, '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i',
            'testsrc=size=160x120:rate=5', '-t', '8', '-pix_fmt', 'yuv420p', '-c:v',
            'libx264', '-y', '/data/fixture.mp4')
        container = subprocess.check_output(['docker', 'run', '-d', '--rm', '--network', 'none',
            # the caller's own unprivileged user: the fixture directory stays private (0700) to it
            '--read-only', '--cap-drop', 'ALL', '--user', f'{os.getuid()}:{os.getgid()}', '--tmpfs',
            '/tmp:rw,nosuid,size=16m', '-v', f'{directory}:/data:ro', '-v',
            f'{config}:/config/go2rtc.yaml:ro', IMAGE], text=True).strip()
        try:
            for attempt in range(15):
                result = subprocess.run(['docker', 'exec', container, 'sh', '-c',
                    'timeout 3 wget -qO /tmp/stream.bin "http://127.0.0.1:1984/api/stream.mjpeg?src=printer" || true; head -c 80 /tmp/stream.bin'],
                    capture_output=True, timeout=8)
                if b'Content-Type: image/jpeg' in result.stdout and b'\xff\xd8\xff' in result.stdout:
                    break
                time.sleep(1)
            else:
                raise RuntimeError('synthetic H264 source did not yield an MJPEG stream')
            print('PASS: isolated H264 fixture produced MJPEG via loopback RTSP')
        finally:
            subprocess.run(['docker', 'stop', container], check=False, capture_output=True)


if __name__ == '__main__':
    main()
