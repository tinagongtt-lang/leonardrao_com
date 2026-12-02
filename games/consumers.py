import json

from asgiref.sync import async_to_sync
from channels.generic.websocket import WebsocketConsumer

from .chess_logic import apply_move, board_state
from .go_logic import apply_move as go_apply_move
from .go_logic import board_state as go_board_state
from .gomoku_logic import apply_move as gomoku_apply_move
from .gomoku_logic import board_state as gomoku_board_state
from .models import ChessGame, GoGame, GomokuGame, XiangqiGame
from .xiangqi_logic import apply_move as xq_apply_move
from .xiangqi_logic import board_state as xq_board_state


class ChessConsumer(WebsocketConsumer):
    def connect(self):
        self.code = self.scope['url_route']['kwargs']['code']
        self.group_name = f'chess_{self.code}'
        try:
            self.game = ChessGame.objects.get(code=self.code)
        except ChessGame.DoesNotExist:
            self.close()
            return
        session = self.scope['session']
        if not session.session_key:
            session.save()
        self.key = session.session_key
        self._join_game()
        async_to_sync(self.channel_layer.group_add)(self.group_name, self.channel_name)
        self.accept()
        self.group_send_state()

    def _join_game(self):
        game = self.game
        changed = False
        if game.mode == 'ai':
            if not game.white_key:
                game.white_key = self.key
                game.status = 'playing'
                changed = True
        else:
            if not game.white_key:
                game.white_key = self.key
                changed = True
            elif self.key != game.white_key and not game.black_key:
                game.black_key = self.key
                game.status = 'playing'
                changed = True
        if changed:
            game.save()

    def disconnect(self, close_code):
        async_to_sync(self.channel_layer.group_discard)(self.group_name, self.channel_name)

    def group_send_state(self):
        from channels.layers import get_channel_layer
        channel_layer = get_channel_layer()
        async_to_sync(channel_layer.group_send)(
            self.group_name,
            {'type': 'broadcast_state'},
        )

    def receive(self, text_data):
        try:
            data = json.loads(text_data)
        except json.JSONDecodeError:
            return
        if data.get('type') == 'move':
            state, error = apply_move(self.game, self.key, data.get('move', ''))
            if error:
                self.send(json.dumps({'type': 'error', 'error': error, 'state': state}))
            self.group_send_state()

    def broadcast_state(self, event):
        self.game.refresh_from_db()
        self.send(json.dumps({
            'type': 'state',
            'state': board_state(self.game, self.key),
        }))


class XiangqiConsumer(WebsocketConsumer):
    def connect(self):
        self.code = self.scope['url_route']['kwargs']['code']
        self.group_name = f'xiangqi_{self.code}'
        try:
            self.game = XiangqiGame.objects.get(code=self.code)
        except XiangqiGame.DoesNotExist:
            self.close()
            return
        session = self.scope['session']
        if not session.session_key:
            session.save()
        self.key = session.session_key
        self._join_game()
        async_to_sync(self.channel_layer.group_add)(self.group_name, self.channel_name)
        self.accept()
        self.group_send_state()

    def _join_game(self):
        game = self.game
        changed = False
        if game.mode == 'ai':
            if not game.red_key:
                game.red_key = self.key
                game.status = 'playing'
                changed = True
        else:
            if not game.red_key:
                game.red_key = self.key
                changed = True
            elif self.key != game.red_key and not game.black_key:
                game.black_key = self.key
                game.status = 'playing'
                changed = True
        if changed:
            game.save()

    def disconnect(self, close_code):
        async_to_sync(self.channel_layer.group_discard)(self.group_name, self.channel_name)

    def group_send_state(self):
        async_to_sync(self.channel_layer.group_send)(
            self.group_name,
            {'type': 'broadcast_state'},
        )

    def receive(self, text_data):
        try:
            data = json.loads(text_data)
        except json.JSONDecodeError:
            return
        if data.get('type') == 'move':
            state, error = xq_apply_move(self.game, self.key, data.get('move', ''))
            if error:
                self.send(json.dumps({'type': 'error', 'error': error, 'state': state}))
            self.group_send_state()

    def broadcast_state(self, event):
        self.game.refresh_from_db()
        self.send(json.dumps({
            'type': 'state',
            'state': xq_board_state(self.game, self.key),
        }))


class GoConsumer(WebsocketConsumer):
    def connect(self):
        self.code = self.scope['url_route']['kwargs']['code']
        self.group_name = f'go_{self.code}'
        try:
            self.game = GoGame.objects.get(code=self.code)
        except GoGame.DoesNotExist:
            self.close()
            return
        session = self.scope['session']
        if not session.session_key:
            session.save()
        self.key = session.session_key
        self._join_game()
        async_to_sync(self.channel_layer.group_add)(self.group_name, self.channel_name)
        self.accept()
        self.group_send_state()

    def _join_game(self):
        game = self.game
        changed = False
        if game.mode == 'ai':
            if not game.black_key:
                game.black_key = self.key
                game.status = 'playing'
                changed = True
        else:
            if not game.black_key:
                game.black_key = self.key
                changed = True
            elif self.key != game.black_key and not game.white_key:
                game.white_key = self.key
                game.status = 'playing'
                changed = True
        if changed:
            game.save()

    def disconnect(self, close_code):
        async_to_sync(self.channel_layer.group_discard)(self.group_name, self.channel_name)

    def group_send_state(self):
        async_to_sync(self.channel_layer.group_send)(
            self.group_name,
            {'type': 'broadcast_state'},
        )

    def receive(self, text_data):
        try:
            data = json.loads(text_data)
        except json.JSONDecodeError:
            return
        if data.get('type') == 'move':
            state, error = go_apply_move(self.game, self.key, data.get('move', ''))
            if error:
                self.send(json.dumps({'type': 'error', 'error': error, 'state': state}))
            self.group_send_state()

    def broadcast_state(self, event):
        self.game.refresh_from_db()
        self.send(json.dumps({
            'type': 'state',
            'state': go_board_state(self.game, self.key),
        }))


class GomokuConsumer(WebsocketConsumer):
    def connect(self):
        self.code = self.scope['url_route']['kwargs']['code']
        self.group_name = f'gomoku_{self.code}'
        try:
            self.game = GomokuGame.objects.get(code=self.code)
        except GomokuGame.DoesNotExist:
            self.close()
            return
        session = self.scope['session']
        if not session.session_key:
            session.save()
        self.key = session.session_key
        self._join_game()
        async_to_sync(self.channel_layer.group_add)(self.group_name, self.channel_name)
        self.accept()
        self.group_send_state()

    def _join_game(self):
        game = self.game
        changed = False
        if game.mode == 'ai':
            if not game.black_key:
                game.black_key = self.key
                game.status = 'playing'
                changed = True
        else:
            if not game.black_key:
                game.black_key = self.key
                changed = True
            elif self.key != game.black_key and not game.white_key:
                game.white_key = self.key
                game.status = 'playing'
                changed = True
        if changed:
            game.save()

    def disconnect(self, close_code):
        async_to_sync(self.channel_layer.group_discard)(self.group_name, self.channel_name)

    def group_send_state(self):
        async_to_sync(self.channel_layer.group_send)(
            self.group_name,
            {'type': 'broadcast_state'},
        )

    def receive(self, text_data):
        try:
            data = json.loads(text_data)
        except json.JSONDecodeError:
            return
        if data.get('type') == 'move':
            state, error = gomoku_apply_move(self.game, self.key, data.get('move', ''))
            if error:
                self.send(json.dumps({'type': 'error', 'error': error, 'state': state}))
            self.group_send_state()

    def broadcast_state(self, event):
        self.game.refresh_from_db()
        self.send(json.dumps({
            'type': 'state',
            'state': gomoku_board_state(self.game, self.key),
        }))


class SandboxConsumer(WebsocketConsumer):
    """诸侯沙盘：连接后按 token 推送个性化全量状态，变化时广播刷新。"""

    GROUP = 'sandbox_all'

    def connect(self):
        from urllib.parse import parse_qs
        self.token = parse_qs(self.scope['query_string'].decode()).get('token', [''])[0]
        async_to_sync(self.channel_layer.group_add)(self.GROUP, self.channel_name)
        self.accept()
        self.send_state()

    def disconnect(self, code):
        from . import sandbox
        with sandbox.lock:
            sandbox.drop_channel(self.token, self.channel_name)
        async_to_sync(self.channel_layer.group_discard)(self.GROUP, self.channel_name)

    def receive(self, text_data=None, bytes_data=None):
        # 客户端可发送 {"token": "..."} 更新身份，或 {} 请求刷新
        try:
            data = json.loads(text_data or '{}')
        except json.JSONDecodeError:
            return
        if isinstance(data.get('token'), str) and data['token'] != self.token:
            from . import sandbox
            with sandbox.lock:
                sandbox.drop_channel(self.token, self.channel_name)
                self.token = data['token']
                sandbox.touch_online(self.token, self.channel_name)
        self.send_state()

    def send_state(self):
        from . import sandbox
        with sandbox.lock:
            sandbox.ensure_loaded()
            sandbox.touch_online(self.token, self.channel_name)
            payload = sandbox.build_state_payload(self.token)
        self.send(text_data=json.dumps(payload, ensure_ascii=False))

    def sandbox_update(self, event):
        self.send_state()
