import mimetypes
import os
import re
from pathlib import Path

from django.conf import settings
from django.http import FileResponse, Http404
from django.shortcuts import render

DOWNLOADS_DIR = Path(getattr(settings, 'DOWNLOADS_DIR', settings.BASE_DIR / 'downloads'))

# 产品 -> 分组 -> [(显示名, 文件名, 说明)]
PRODUCTS = {
    'lumen3dlogic': {
        'title': '流光回路 LUMEN 3D Logic',
        'version': '1.0.0',
        'groups': [
            ('Windows', [
                ('Windows x64 安装包', 'Lumen3DLogic-Setup-1.0.0-win-x64.exe', 'Intel/AMD 处理器'),
                ('Windows ARM64 安装包', 'Lumen3DLogic-Setup-1.0.0-win-arm64.exe', '骁龙等 ARM 设备'),
                ('Windows 通用安装包', 'Lumen3DLogic-Setup-1.0.0-win.exe', '自动识别架构'),
            ]),
            ('macOS', [
                ('macOS Intel (x64)', 'Lumen3DLogic-1.0.0-mac-x64.dmg', 'dmg 镜像'),
                ('macOS Apple Silicon', 'Lumen3DLogic-1.0.0-mac-arm64.dmg', 'dmg 镜像'),
            ]),
            ('Linux', [
                ('Linux x86_64 AppImage', 'Lumen3DLogic-1.0.0-linux-x86_64.AppImage', '免安装，赋可执行权限运行'),
                ('Linux ARM64 AppImage', 'Lumen3DLogic-1.0.0-linux-arm64.AppImage', '免安装，赋可执行权限运行'),
                ('Linux amd64 .deb', 'Lumen3DLogic-1.0.0-linux-amd64.deb', 'Debian/Ubuntu 系'),
                ('Linux arm64 .deb', 'Lumen3DLogic-1.0.0-linux-arm64.deb', 'Debian/Ubuntu 系'),
            ]),
            ('联机中转', [
                ('中转服务器 v1.0.1', 'Lumen3DLogic-Relay-1.0.1.zip', '零依赖 Node ≥18，见包内 README'),
                ('中转服务器 v1.0.0', 'Lumen3DLogic-Relay-1.0.0.zip', '零依赖 Node ≥18，见包内 README'),
            ]),
        ],
    },
}


def _human(n):
    for u in ('B', 'KB', 'MB', 'GB'):
        if n < 1024 or u == 'GB':
            return f'{n:.1f} {u}' if u != 'B' else f'{n} B'
        n /= 1024


def product_page(request, slug):
    prod = PRODUCTS.get(slug)
    if not prod:
        raise Http404
    groups = []
    for title, items in prod['groups']:
        rows = []
        for label, fname, note in items:
            p = DOWNLOADS_DIR / slug / fname
            rows.append({
                'label': label, 'note': note,
                'size': _human(p.stat().st_size) if p.is_file() else None,
                'url': f"/downloads/{slug}/file/{fname}" if p.is_file() else None,
            })
        groups.append({'title': title, 'rows': rows})
    return render(request, 'core/downloads/product.html', {
        'prod': prod, 'slug': slug, 'groups': groups,
    })


def download_file(request, slug, fname):
    prod = PRODUCTS.get(slug)
    if not prod:
        raise Http404
    allowed = {f for _, items in prod['groups'] for _, f, _ in items}
    if fname not in allowed or '/' in fname or '..' in fname:
        raise Http404
    path = DOWNLOADS_DIR / slug / fname
    if not path.is_file():
        raise Http404
    size = path.stat().st_size
    ctype = mimetypes.guess_type(fname)[0] or 'application/octet-stream'
    headers = {
        'Content-Disposition': f'attachment; filename="{fname}"',
        'Accept-Ranges': 'bytes',
        'X-Content-Type-Options': 'nosniff',
    }
    # Range 断点续传（大文件必备）
    m = re.match(r'bytes=(\d*)-(\d*)', request.headers.get('Range', ''))
    if m and (m.group(1) or m.group(2)):
        start = int(m.group(1)) if m.group(1) else max(0, size - int(m.group(2)) - 1)
        end = int(m.group(2)) if m.group(2) else size - 1
        end = min(end, size - 1)
        if start > end or start >= size:
            from django.http import HttpResponse
            return HttpResponse(status=416, headers={'Content-Range': f'bytes */{size}'})
        length = end - start + 1
        f = open(path, 'rb')
        f.seek(start)

        class _Limited:
            def __init__(self, fh, n):
                self.fh, self.left = fh, n
            def read(self, size=-1):
                if self.left <= 0:
                    return b''
                if size is None or size < 0 or size > self.left:
                    size = self.left
                d = self.fh.read(size)
                self.left -= len(d)
                return d
            def close(self):
                self.fh.close()

        resp = FileResponse(_Limited(f, length), status=206, content_type=ctype)
        resp['Content-Range'] = f'bytes {start}-{end}/{size}'
        resp['Content-Length'] = length
        for k, v in headers.items():
            resp[k] = v
        return resp
    resp = FileResponse(open(path, 'rb'), content_type=ctype)
    resp['Content-Length'] = size
    for k, v in headers.items():
        resp[k] = v
    return resp
