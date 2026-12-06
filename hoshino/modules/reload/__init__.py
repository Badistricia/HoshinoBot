import ast
import asyncio
import importlib
import json
import logging
import os
import re
import sys
import time
from collections import defaultdict
from typing import Dict, List, Optional, Set

import nonebot
from nonebot import CommandSession, on_command
from nonebot.command import CommandManager
from nonebot.message import MessagePreprocessorManager
from nonebot.natural_language import NLPManager
from nonebot.notice_request import EventManager
from nonebot.plugin import PluginManager

import hoshino
from hoshino import service as hoshino_service
from hoshino import trigger
from hoshino.service import Service

MODULES_DIR = os.path.realpath(os.path.dirname(os.path.dirname(__file__)))
RESTART_NOTIFY_FILE = '/tmp/hoshino_restart_notify.json'
RESTART_NOTIFY_MAX_AGE = 120
_MOD_NAME_RE = re.compile(r'^[A-Za-z0-9_\-]+$')

bot = nonebot.get_bot()
logger = hoshino.log.new_logger('reload', hoshino.config.DEBUG)


def _is_superuser(session: CommandSession) -> bool:
    return session.event.user_id in nonebot.get_bot().config.SUPERUSERS


def _matches_module(module_name: Optional[str], mod_prefix: str) -> bool:
    return bool(module_name) and (
        module_name == mod_prefix or module_name.startswith(mod_prefix + '.')
    )


def _func_matches(func, mod_prefix: str) -> bool:
    seen = set()
    cur = func
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if _matches_module(getattr(cur, '__module__', None), mod_prefix):
            return True
        cur = getattr(cur, '__wrapped__', None)
    return False


def _validate_module_syntax(mod_dir: str) -> Optional[str]:
    """Pre-validate all .py files under mod_dir with ast.parse before touching live registries."""
    for root, dirs, files in os.walk(mod_dir):
        dirs[:] = [d for d in dirs if d != '__pycache__']
        for fname in sorted(files):
            if not fname.endswith('.py'):
                continue
            fpath = os.path.join(root, fname)
            rel_path = os.path.relpath(fpath, mod_dir)
            try:
                with open(fpath, 'rb') as f:
                    src = f.read()
                ast.parse(src, filename=rel_path)
            except SyntaxError as e:
                return (
                    f'语法检查未通过，已中止重载：\n'
                    f'文件：{rel_path} 第 {e.lineno or "?"} 行\n'
                    f'错误：{e.msg}'
                )
            except OSError as e:
                return f'读取文件失败，已中止重载：{rel_path} ({e})'
    return None


def _prune_event_bus(bus, mod_prefix: str) -> int:
    removed = 0
    if bus is None:
        return removed
    for attr in ('_subscribers', '_hooks_before'):
        mapping = getattr(bus, attr, None)
        if not isinstance(mapping, dict):
            continue
        for ev_name in list(mapping.keys()):
            handlers = mapping[ev_name]
            to_remove = [fn for fn in list(handlers) if _func_matches(fn, mod_prefix)]
            for fn in to_remove:
                handlers.discard(fn)
                removed += 1
    return removed


def _unload_module(mod_name: str) -> Dict[str, int]:
    """Cleanly unload all registries and sys.modules entries for hoshino.modules.<mod_name>."""
    mod_prefix = f'hoshino.modules.{mod_name}'
    stats = {
        'services': 0,
        'triggers': 0,
        'jobs': 0,
        'nonebot': 0,
        'modules': 0,
    }

    # 1. Identify Services belonging to this module via sys.modules and trigger registries
    target_sv_names: Set[str] = set()
    for mname, mod_obj in list(sys.modules.items()):
        if not _matches_module(mname, mod_prefix) or mod_obj is None:
            continue
        mod_dict = getattr(mod_obj, '__dict__', None)
        if not mod_dict:
            continue
        for val in list(mod_dict.values()):
            if isinstance(val, Service):
                target_sv_names.add(val.name)

    def _scan_sfs_for_services(items):
        for _, sfs in items:
            for sf in sfs:
                if _func_matches(sf.func, mod_prefix) and getattr(sf, 'sv', None) is not None:
                    target_sv_names.add(sf.sv.name)

    _scan_sfs_for_services(list(trigger.prefix.trie.items()))
    _scan_sfs_for_services(list(trigger.suffix.trie.items()))
    _scan_sfs_for_services(list(trigger.keyword.allkw.items()))
    _scan_sfs_for_services(list(trigger.rex.allrex.items()))

    # Remove Services from _loaded_services and _service_bundle
    for sv_name in target_sv_names:
        if hoshino_service._loaded_services.pop(sv_name, None) is not None:
            stats['services'] += 1

    for bundle_name in list(hoshino_service._service_bundle.keys()):
        sv_list = hoshino_service._service_bundle[bundle_name]
        remaining = [sv for sv in sv_list if sv.name not in target_sv_names]
        if remaining:
            hoshino_service._service_bundle[bundle_name] = remaining
        else:
            del hoshino_service._service_bundle[bundle_name]

    # 2. Prune Hoshino triggers (prefix, suffix, keyword, rex)
    def _prune_trigger_container(container) -> int:
        cnt = 0
        for key, sfs in list(container.items()):
            kept = [
                sf for sf in sfs
                if not (
                    _func_matches(sf.func, mod_prefix)
                    or (getattr(sf, 'sv', None) is not None and sf.sv.name in target_sv_names)
                )
            ]
            diff = len(sfs) - len(kept)
            if diff > 0:
                cnt += diff
                if kept:
                    container[key] = kept
                else:
                    del container[key]
        return cnt

    stats['triggers'] += _prune_trigger_container(trigger.prefix.trie)
    stats['triggers'] += _prune_trigger_container(trigger.suffix.trie)
    stats['triggers'] += _prune_trigger_container(trigger.keyword.allkw)
    stats['triggers'] += _prune_trigger_container(trigger.rex.allrex)

    # 3. Remove APScheduler jobs
    scheduler = getattr(nonebot, 'scheduler', None)
    if scheduler is not None:
        for job in list(scheduler.get_jobs()):
            if _func_matches(job.func, mod_prefix):
                try:
                    job.remove()
                    stats['jobs'] += 1
                except Exception:
                    pass

    # 4. Prune NoneBot 1.9.1 internal registries
    # 4a. PluginManager._plugins & _unloaded_plugins_fast
    for mp in list(PluginManager._plugins.keys()):
        if _matches_module(mp, mod_prefix):
            if PluginManager.remove_plugin(mp):
                stats['nonebot'] += 1

    unloaded_fast = getattr(PluginManager, '_unloaded_plugins_fast', None)
    if isinstance(unloaded_fast, dict):
        for mp in list(unloaded_fast.keys()):
            if _matches_module(mp, mod_prefix):
                unloaded_fast.pop(mp, None)

    # 4b. CommandManager (_commands, _aliases, _patterns, _switches)
    for cmd_name, cmd in list(CommandManager._commands.items()):
        if _func_matches(cmd.func, mod_prefix):
            CommandManager.remove_command(cmd_name)
            stats['nonebot'] += 1

    for alias, cmd in list(CommandManager._aliases.items()):
        if _func_matches(cmd.func, mod_prefix):
            CommandManager._aliases.pop(alias, None)
            stats['nonebot'] += 1

    for pattern, cmd in list(CommandManager._patterns.items()):
        if _func_matches(cmd.func, mod_prefix):
            CommandManager._patterns.pop(pattern, None)
            stats['nonebot'] += 1

    for cmd in list(CommandManager._switches.keys()):
        if _func_matches(cmd.func, mod_prefix):
            CommandManager._switches.pop(cmd, None)

    # 4c. NLPManager
    for proc in list(NLPManager._nl_processors):
        if _func_matches(proc.func, mod_prefix):
            NLPManager.remove_nl_processor(proc)
            stats['nonebot'] += 1

    # 4d. EventManager (Notice & Request handlers)
    stats['nonebot'] += _prune_event_bus(EventManager.bus, mod_prefix)

    # 4e. MessagePreprocessorManager
    for mp in list(MessagePreprocessorManager.preprocessors):
        if _func_matches(mp.func, mod_prefix):
            MessagePreprocessorManager.remove_message_preprocessor(mp)
            stats['nonebot'] += 1

    # 4f. aiocqhttp bot._bus (on_message / on_meta_event / etc.)
    current_bot = nonebot.get_bot()
    stats['nonebot'] += _prune_event_bus(getattr(current_bot, '_bus', None), mod_prefix)

    # 5. Evict sys.modules entries
    for mname in list(sys.modules.keys()):
        if _matches_module(mname, mod_prefix):
            sys.modules.pop(mname, None)
            stats['modules'] += 1

    importlib.invalidate_caches()
    return stats


class _ReloadErrorCapture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.ERROR)
        self.messages: List[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def _group_loaded_services() -> Dict[str, List[str]]:
    sv_to_mod: Dict[str, str] = {}

    for mname, mod_obj in list(sys.modules.items()):
        if not mname.startswith('hoshino.modules.') or mod_obj is None:
            continue
        parts = mname.split('.')
        if len(parts) < 3:
            continue
        top_mod = parts[2]
        mod_dict = getattr(mod_obj, '__dict__', None)
        if not mod_dict:
            continue
        for val in list(mod_dict.values()):
            if isinstance(val, Service) and val.name not in sv_to_mod:
                sv_to_mod[val.name] = top_mod

    for container in (
        trigger.prefix.trie,
        trigger.suffix.trie,
        trigger.keyword.allkw,
        trigger.rex.allrex,
    ):
        for _, sfs in list(container.items()):
            for sf in sfs:
                sv = getattr(sf, 'sv', None)
                if sv is None or sv.name in sv_to_mod:
                    continue
                fn_mod = getattr(sf.func, '__module__', '') or ''
                if fn_mod.startswith('hoshino.modules.'):
                    parts = fn_mod.split('.')
                    if len(parts) >= 3:
                        sv_to_mod[sv.name] = parts[2]

    grouped: Dict[str, List[str]] = defaultdict(list)
    for sv_name in sorted(hoshino_service._loaded_services.keys()):
        mod_key = sv_to_mod.get(sv_name, '其他')
        grouped[mod_key].append(sv_name)
    return dict(grouped)


@on_command('重载插件', aliases=('热重载', 'hotreload'), only_to_me=False)
async def cmd_hotreload(session: CommandSession):
    if not _is_superuser(session):
        return

    mod_name = session.current_arg_text.strip()
    if not mod_name:
        await session.finish('用法：重载插件 <模块名>')

    if not _MOD_NAME_RE.match(mod_name):
        await session.finish(f'非法模块名：{mod_name}')

    if mod_name == 'reload':
        await session.finish('reload 模块不支持热重载，请使用「重启bot」~')

    mod_dir = os.path.realpath(os.path.join(MODULES_DIR, mod_name))
    if not mod_dir.startswith(MODULES_DIR + os.sep) or not os.path.isdir(mod_dir):
        await session.finish(f'未找到模块目录：{mod_name}')

    syntax_err = _validate_module_syntax(mod_dir)
    if syntax_err:
        await session.finish(syntax_err)

    t0 = time.monotonic()
    mod_prefix = f'hoshino.modules.{mod_name}'
    err_capture = _ReloadErrorCapture()

    try:
        _unload_module(mod_name)
        services_before = set(hoshino_service._loaded_services.keys())

        nonebot.logger.addHandler(err_capture)
        try:
            loaded_plugins = nonebot.load_plugins(mod_dir, mod_prefix)
        finally:
            nonebot.logger.removeHandler(err_capture)

        services_after = set(hoshino_service._loaded_services.keys())
        new_services = sorted(services_after - services_before)
        elapsed_ms = int((time.monotonic() - t0) * 1000)

        if err_capture.messages:
            err_preview = '\n'.join(err_capture.messages[:3])
            await session.finish(
                f'重载 {mod_name} 出现错误（耗时 {elapsed_ms}ms）：\n'
                f'{err_preview}\n'
                f'如状态异常请执行「重启bot」恢复~'
            )

        sv_text = '、'.join(new_services) if new_services else '无'
        await session.finish(
            f'热重载 {mod_name} 成功（耗时 {elapsed_ms}ms）\n'
            f'加载插件数：{len(loaded_plugins)}\n'
            f'已加载 Service：{sv_text}'
        )
    except nonebot.command._FinishException:
        raise
    except Exception as e:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        logger.exception(e)
        await session.finish(
            f'重载 {mod_name} 失败（耗时 {elapsed_ms}ms）：{type(e).__name__}: {e}\n'
            f'请检查日志或执行「重启bot」恢复~'
        )


@on_command('模块列表', aliases=('lsmod',), only_to_me=False)
async def cmd_list_modules(session: CommandSession):
    if not _is_superuser(session):
        return

    modules_on = sorted(getattr(hoshino.config, 'MODULES_ON', []))
    grouped = _group_loaded_services()

    lines = [
        f'已启用模块 ({len(modules_on)})：',
        ', '.join(modules_on) if modules_on else '无',
        '',
        f'已加载 Service ({len(hoshino_service._loaded_services)})：',
    ]
    for mod_key in sorted(grouped.keys(), key=lambda k: (k == '其他', k)):
        sv_names = ', '.join(grouped[mod_key])
        lines.append(f'- {mod_key}: {sv_names}')

    await session.finish('\n'.join(lines))


@on_command('重启bot', aliases=('reboot', '重启'), only_to_me=False)
async def cmd_restart_bot(session: CommandSession):
    if not _is_superuser(session):
        return

    notify_payload = {
        'group_id': getattr(session.event, 'group_id', None),
        'user_id': getattr(session.event, 'user_id', None),
        'self_id': getattr(session.event, 'self_id', None),
        'timestamp': time.time(),
    }
    try:
        with open(RESTART_NOTIFY_FILE, 'w', encoding='utf-8') as f:
            json.dump(notify_payload, f)
    except OSError as e:
        logger.warning(f'Failed to write restart notify file: {e}')

    await session.send('正在重启凯留，预计 3~5 秒恢复~')

    async def _delayed_restart():
        await asyncio.sleep(0.8)
        try:
            await asyncio.create_subprocess_exec('systemctl', 'restart', 'hoshino')
        except Exception as e:
            logger.error(f'Failed to run systemctl restart hoshino: {e}')

    asyncio.create_task(_delayed_restart())


@bot.on_websocket_connection
async def _on_ws_connect_notify(event):
    if not os.path.exists(RESTART_NOTIFY_FILE):
        return

    try:
        with open(RESTART_NOTIFY_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
        os.remove(RESTART_NOTIFY_FILE)
    except FileNotFoundError:
        return
    except Exception as e:
        logger.warning(f'Failed to read restart notify file: {e}')
        try:
            os.remove(RESTART_NOTIFY_FILE)
        except OSError:
            pass
        return

    ts = data.get('timestamp', 0)
    if time.time() - ts >= RESTART_NOTIFY_MAX_AGE:
        return

    await asyncio.sleep(1.0)
    current_bot = nonebot.get_bot()
    self_id = getattr(event, 'self_id', None) or data.get('self_id')
    kwargs = {'self_id': self_id} if self_id is not None else {}

    try:
        if data.get('group_id'):
            await current_bot.send_group_msg(
                group_id=data['group_id'],
                message='凯留已重新上线~',
                **kwargs,
            )
        elif data.get('user_id'):
            await current_bot.send_private_msg(
                user_id=data['user_id'],
                message='凯留已重新上线~',
                **kwargs,
            )
    except Exception as e:
        logger.warning(f'Failed to send online receipt: {e}')
