import secrets

from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_POST

from .chess_logic import INITIAL_FEN
from .go_engine import empty_board
from .gomoku_engine import empty_board as gomoku_empty_board
from .models import ChessGame, GoGame, GomokuGame, XiangqiGame
from .xiangqi_logic import INITIAL_FEN as XQ_INITIAL_FEN


def index(request):
    return render(request, 'games/index.html')


def game2048(request):
    return render(request, 'games/2048.html')


def maze3d(request):
    return render(request, 'games/maze3d.html')


def sudoku(request):
    return render(request, 'games/sudoku.html')


def crazy_stj(request):
    return render(request, 'games/crazy_stj.html')


def minesweeper(request):
    return render(request, 'games/minesweeper.html')


def _ensure_session(request):
    if not request.session.session_key:
        request.session.save()


def chess_home(request):
    return render(request, 'games/chess.html')


@require_POST
def chess_new(request):
    mode = request.POST.get('mode', 'ai')
    if mode not in ('ai', 'pvp'):
        mode = 'ai'
    try:
        difficulty = int(request.POST.get('level', '1'))
    except ValueError:
        difficulty = 1
    difficulty = max(1, min(difficulty, 4))
    _ensure_session(request)
    game = ChessGame.objects.create(
        code=secrets.token_hex(4),
        mode=mode,
        difficulty=difficulty,
        fen=INITIAL_FEN,
        status='waiting' if mode == 'pvp' else 'playing',
        white_key=request.session.session_key,
    )
    return redirect('games:chess_detail', code=game.code)


def chess_detail(request, code):
    game = get_object_or_404(ChessGame, code=code)
    _ensure_session(request)
    if game.mode == 'pvp' and not game.white_key:
        game.white_key = request.session.session_key
        game.save(update_fields=['white_key'])
    elif game.mode == 'ai' and not game.white_key:
        game.white_key = request.session.session_key
        game.status = 'playing'
        game.save(update_fields=['white_key', 'status'])
    return render(request, 'games/chess_board.html', {
        'game': game,
        'share_url': request.build_absolute_uri(),
    })


def xiangqi_home(request):
    return render(request, 'games/xiangqi.html')


@require_POST
def xiangqi_new(request):
    mode = request.POST.get('mode', 'ai')
    if mode not in ('ai', 'pvp'):
        mode = 'ai'
    try:
        difficulty = int(request.POST.get('level', '1'))
    except ValueError:
        difficulty = 1
    difficulty = max(1, min(difficulty, 4))
    _ensure_session(request)
    game = XiangqiGame.objects.create(
        code=secrets.token_hex(4),
        mode=mode,
        difficulty=difficulty,
        fen=XQ_INITIAL_FEN,
        status='waiting' if mode == 'pvp' else 'playing',
        red_key=request.session.session_key,
    )
    return redirect('games:xiangqi_detail', code=game.code)


def xiangqi_detail(request, code):
    game = get_object_or_404(XiangqiGame, code=code)
    _ensure_session(request)
    if game.mode == 'pvp' and not game.red_key:
        game.red_key = request.session.session_key
        game.save(update_fields=['red_key'])
    elif game.mode == 'ai' and not game.red_key:
        game.red_key = request.session.session_key
        game.status = 'playing'
        game.save(update_fields=['red_key', 'status'])
    return render(request, 'games/xiangqi_board.html', {
        'game': game,
        'share_url': request.build_absolute_uri(),
    })


def go_home(request):
    return render(request, 'games/go.html')


@require_POST
def go_new(request):
    mode = request.POST.get('mode', 'ai')
    if mode not in ('ai', 'pvp'):
        mode = 'ai'
    try:
        difficulty = int(request.POST.get('level', '1'))
        size = int(request.POST.get('size', '19'))
    except ValueError:
        difficulty, size = 1, 19
    difficulty = max(1, min(difficulty, 4))
    if size not in (9, 13, 19):
        size = 19
    _ensure_session(request)
    game = GoGame.objects.create(
        code=secrets.token_hex(4),
        mode=mode,
        difficulty=difficulty,
        size=size,
        board=empty_board(size),
        turn='black',
        status='waiting' if mode == 'pvp' else 'playing',
        black_key=request.session.session_key,
    )
    return redirect('games:go_detail', code=game.code)


def go_detail(request, code):
    game = get_object_or_404(GoGame, code=code)
    _ensure_session(request)
    if game.mode == 'pvp' and not game.black_key:
        game.black_key = request.session.session_key
        game.save(update_fields=['black_key'])
    elif game.mode == 'ai' and not game.black_key:
        game.black_key = request.session.session_key
        game.status = 'playing'
        game.save(update_fields=['black_key', 'status'])
    return render(request, 'games/go_board.html', {
        'game': game,
        'share_url': request.build_absolute_uri(),
    })


def gomoku_home(request):
    return render(request, 'games/gomoku.html')


@require_POST
def gomoku_new(request):
    mode = request.POST.get('mode', 'ai')
    if mode not in ('ai', 'pvp'):
        mode = 'ai'
    try:
        difficulty = int(request.POST.get('level', '1'))
    except ValueError:
        difficulty = 1
    difficulty = max(1, min(difficulty, 4))
    _ensure_session(request)
    game = GomokuGame.objects.create(
        code=secrets.token_hex(4),
        mode=mode,
        difficulty=difficulty,
        board=gomoku_empty_board(),
        turn='black',
        status='waiting' if mode == 'pvp' else 'playing',
        black_key=request.session.session_key,
    )
    return redirect('games:gomoku_detail', code=game.code)


def gomoku_detail(request, code):
    game = get_object_or_404(GomokuGame, code=code)
    _ensure_session(request)
    if game.mode == 'pvp' and not game.black_key:
        game.black_key = request.session.session_key
        game.save(update_fields=['black_key'])
    elif game.mode == 'ai' and not game.black_key:
        game.black_key = request.session.session_key
        game.status = 'playing'
        game.save(update_fields=['black_key', 'status'])
    return render(request, 'games/gomoku_board.html', {
        'game': game,
        'share_url': request.build_absolute_uri(),
    })


# ---------- 2.5D 诸侯沙盘 ----------

from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt

from . import sandbox


def _sandbox_broadcast():
    from asgiref.sync import async_to_sync
    from channels.layers import get_channel_layer
    layer = get_channel_layer()
    if layer:
        async_to_sync(layer.group_send)('sandbox_all', {'type': 'sandbox_update'})


@cache_control(no_cache=True)
def sandbox_page(request):
    with sandbox.lock:
        sandbox.ensure_loaded()
        seed = sandbox.map_seed
    return render(request, 'games/sandbox.html', {'map_seed': seed, 'deploy_v': sandbox.DEPLOY_V})


def sandbox_api_state(request):
    tok = request.GET.get('token', '')
    with sandbox.lock:
        sandbox.ensure_loaded()
        return JsonResponse(sandbox.build_state_payload(tok))


@csrf_exempt
@require_POST
def sandbox_api_register(request):
    import json
    try:
        body = json.loads(request.body or b'{}')
    except json.JSONDecodeError:
        body = {}
    with sandbox.lock:
        sandbox.ensure_loaded()
        ok, tok = sandbox.register(
            str(body.get('name', '')).strip(),
            str(body.get('guohao', '')).strip(),
            str(body.get('country', '')).strip(),
            str(body.get('title', '')).strip(),
            old_tok=str(body.get('token', '')).strip() or None,
        )
        if ok:
            sandbox.save_state()
    if ok:
        _sandbox_broadcast()
    return JsonResponse({'ok': ok, 'token': tok})


@csrf_exempt
@require_POST
def sandbox_api_action(request):
    import json
    try:
        body = json.loads(request.body or b'{}')
    except json.JSONDecodeError:
        body = {}
    tok = str(body.get('token', '')).strip()
    act = str(body.get('act', '')).strip()

    with sandbox.lock:
        sandbox.ensure_loaded()
        if act == 'reset_game':
            if request.user.is_authenticated and request.user.is_superuser:
                sandbox.reset_whole_game()
                sandbox.save_state()
                _sandbox_broadcast()
                return JsonResponse({'ok': True, 'reset': True})
            return JsonResponse({'ok': False})
        c = sandbox.tokens.get(tok)
        if not c or c not in sandbox.players:
            return JsonResponse({'ok': False})
        if act == 'build_city':
            sandbox.action_build_city(c, str(body.get('city_name', '')), body.get('x'), body.get('z'))
        elif act == 'build_bridge':
            sandbox.action_build_bridge(c, body.get('x'), body.get('z'))
        elif act == 'set_capital':
            sandbox.action_set_capital(c, str(body.get('target_cap', '')))
        elif act == 'upgrade_city':
            sandbox.action_upgrade_city(c, str(body.get('target_city', '')))
        elif act == 'scout':
            sandbox.action_scout(c, str(body.get('target_c', '')))
        elif act == 'buy_liang':
            try:
                sandbox.action_buy_liang(c, int(body.get('amount', 0)))
            except (ValueError, TypeError):
                pass
        elif act == 'buy_bing':
            try:
                sandbox.action_buy_bing(c, int(body.get('amount', 0)))
            except (ValueError, TypeError):
                pass
        elif act == 'attack':
            try:
                sandbox.action_attack(
                    c,
                    str(body.get('target_c', '')),
                    str(body.get('target_city', '')),
                    int(body.get('send_bing', 0)),
                    int(body.get('send_liang', 0)),
                    use_bridges=bool(body.get('use_bridges', True)),
                    joint=bool(body.get('joint', False)),
                    route=body.get('route'),
                    avoid=bool(body.get('avoid', False)),
                )
            except (ValueError, TypeError):
                pass
        elif act == 'chase':
            try:
                sandbox.action_chase(c, str(body.get('task_id', '')),
                                     int(body.get('send_bing', 0)), int(body.get('send_liang', 0)))
            except (ValueError, TypeError):
                pass
        elif act == 'set_granary':
            sandbox.action_set_granary(c, str(body.get('target_city', '')))
        elif act == 'mine':
            try:
                sandbox.action_send_miners(c, body.get('x'), body.get('z'), int(body.get('miners', 0)))
            except (TypeError, ValueError):
                pass
        elif act == 'recall_mine':
            sandbox.action_recall_mine(c, str(body.get('mine_id', '')))
        elif act == 'raid_mine':
            sandbox.action_raid_mine(c, str(body.get('mine_id', '')))
        elif act == 'sell_ore':
            sandbox.action_sell_ore(c)
        elif act == 'exchange_ore':
            try:
                sandbox.action_exchange_ore(c, body.get('dir', ''), int(body.get('n', 1) or 0))
            except (TypeError, ValueError):
                pass
        elif act == 'upgrade_weapon':
            sandbox.action_upgrade_weapon(c)
        elif act == 'abdicate':
            sandbox.action_abdicate(c, str(body.get('heir', '')))
        elif act == 'gift':
            try:
                sandbox.action_gift(c, body.get('target', ''),
                                    int(body.get('bing', 0) or 0), int(body.get('liang', 0) or 0),
                                    body.get('ore') or {})
            except (TypeError, ValueError):
                pass
        elif act == 'breakout':
            try:
                sandbox.action_breakout(c, int(body.get('send_bing', 0)), int(body.get('send_liang', 0)))
            except (TypeError, ValueError):
                pass
        elif act in ('ally_offer', 'ally_accept', 'ally_refuse', 'ally_break',
                     'truce_offer', 'truce_accept', 'truce_refuse'):
            target = body.get('target', '')
            if act == 'truce_offer':
                try:
                    sandbox.action_truce_offer(c, target, int(body.get('hours', 12)))
                except (TypeError, ValueError):
                    pass
            else:
                getattr(sandbox, f'action_{act}')(c, target)
        elif act == 'destroy_bridge':
            sandbox.action_destroy_bridge(c, str(body.get('bridge_id', '')))
        elif act == 'next_day':
            pass  # 时钟自动推进，不再手动结束
        sandbox.save_state()
        _sandbox_broadcast()
    return JsonResponse({'ok': True})
