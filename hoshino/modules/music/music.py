import datetime
import typing

from aiocqhttp.message import MessageSegment

from hoshino import Service, logger
from hoshino.typing import CQHttpError

from .search_netease_cloud_music import search as search163
from .search_qq_music import search as searchqq
from ._music_detail import fetch_music_detail
from ._card_renderer import render_music_card_b64

sv = Service(
    '点歌',
    enable_on_default=True,
    visible=True,
    help_="[点歌 好日子] 混合搜索\n"
          "[搜网易云 好日子] 搜索网易云\n"
          "[搜QQ音乐 好日子] 搜索QQ音乐",
    bundle='pcr娱乐'
)

cool_down = datetime.timedelta(minutes=3)  # 冷却时间
expire = datetime.timedelta(minutes=2)

temp = {}
temp_ts = {}
last_check = {}


def _cleanup_expired_state():
    now = datetime.datetime.now()
    for k in [k for k, ts in temp_ts.items() if now - ts > expire * 2]:
        temp_ts.pop(k, None)
        temp.pop(k, None)
    for k in [k for k, ts in last_check.items() if now - ts > cool_down * 2]:
        last_check.pop(k, None)


async def _send_song_fallback(bot, ev, song: dict):
    """原逻辑兜底：优先发音乐卡片；卡片签名服务不可用时退化为 封面图 + 文字链接"""
    try:
        if song.get('type') == '163':
            music = MessageSegment.music(song['type'], song['id'])
        else:
            custom_data = {
                k: v for k, v in song.items()
                if k in ('type', 'subtype', 'url', 'image', 'title', 'content', 'audio')
            }
            music = MessageSegment(type_='music', data=custom_data)
        await bot.send(ev, music)
        return
    except CQHttpError as e:
        logger.warning(f'音乐卡片发送失败，改用图文：{type(e).__name__} {e}')

    text = f'{song["name"]} - {song.get("artists", "")}\n{song.get("url", "")}'
    if song.get('image'):
        await bot.send(ev, MessageSegment.image(song['image']) + text.strip())
    else:
        await bot.send(ev, text.strip())


async def send_song(bot, ev, song: dict):
    """优先渲染并发送 2x 高清音乐卡片（纯图片），失败时平滑回退到原逻辑"""
    try:
        detail = await fetch_music_detail(song)
        img_b64 = await render_music_card_b64(detail)
        await bot.send(ev, MessageSegment.image(f'base64://{img_b64}'))
        return
    except Exception as e:
        logger.warning(f'高清音乐卡片渲染/发送失败，回退原逻辑：{type(e).__name__}: {e}')

    await _send_song_fallback(bot, ev, song)


@sv.on_prefix(['选', '选择', '选歌'])
async def choose_song(bot, ev):
    key = f'{ev.group_id}-{ev.user_id}'
    if key not in temp:
        if str(ev.group_id) in last_check and datetime.datetime.now() - last_check[str(ev.group_id)] < expire:
            await bot.send(ev, '不可以替他人选歌哦', at_sender=True)
        return
    song_dict = temp[key]
    song_idx = []
    for msg_seg in ev.message:
        if msg_seg.type == 'text' and msg_seg.data['text']:
            song_idx.append(msg_seg.data['text'].strip())
    if not song_idx:
        await bot.send(ev, '你想听什么呀?', at_sender=True)
    else:
        song_idx = ''.join(song_idx)
        for idx in song_idx:
            if idx in song_dict:
                await send_song(bot, ev, song_dict[idx])
        temp.pop(key, None)
        temp_ts.pop(key, None)
        last_check.pop(str(ev.group_id), None)
        # else:
        #     await bot.send(ev, '只能选择列表中有的歌曲哦', at_sender=True)


@sv.on_prefix(('点歌', '搜歌曲', '我想听'))
async def to_apply_for_title(bot, ev):
    _cleanup_expired_state()
    cd_key = f'cd-{ev.group_id}-{ev.user_id}'
    if cd_key in last_check:
        intervals = datetime.datetime.now() - last_check[cd_key]
        if intervals < cool_down:
            await bot.send(ev, f'人家很忙，请{(cool_down - intervals).seconds}秒之后再点歌哦~')
            return
    music_name = []
    for msg_seg in ev.message:
        if msg_seg.type == 'text' and msg_seg.data['text']:
            music_name.append(msg_seg.data['text'].strip())
    if not music_name:
        await bot.send(ev, '你想听什么呀?', at_sender=True)
    else:
        music_name = ''.join(music_name)
        song_list = await search_music(music_name)
        if song_list:
            key = f'{ev.group_id}-{ev.user_id}'
            temp[key] = {}
            temp_ts[key] = datetime.datetime.now()
            # _music = MessageSegment.music(type_=_type, id_=_id)
            msg = ['我找到了这些~!']
            flag = True
            if song_list[0]['type'] == '163':
                msg.append('=== 网易云音乐 ===')
            for idx, song in enumerate(song_list):
                if song.get('subtype') == 'qq' and flag:
                    msg.append('=== QQ 音乐 ===')
                    flag = False
                msg.append(
                    f'{idx}. {song["name"]} - {song["artists"]}'
                )
                temp[key][str(idx)] = song
            msg.append('=' * 13)
            msg.append('发送[选择]+序号来听歌吧~')
            await bot.send(ev, '\n'.join(msg), at_sender=True)
            last_check[str(ev.group_id)] = datetime.datetime.now()
            last_check[cd_key] = datetime.datetime.now()
        else:
            await bot.send(ev, '什么也没有找到的说OxO')


@sv.on_prefix(('搜163', '搜网易云'))
async def search_netease_cloud_music(bot, ev):
    cd_key = f'cd-{ev.group_id}-{ev.user_id}'
    if cd_key in last_check:
        intervals = datetime.datetime.now() - last_check[cd_key]
        if intervals < cool_down:
            await bot.send(ev, f'人家很忙，请{(cool_down - intervals).seconds}秒之后再点歌哦~')
            return
    music_name = []
    for msg_seg in ev.message:
        if msg_seg.type == 'text' and msg_seg.data['text']:
            music_name.append(msg_seg.data['text'].strip())
    if not music_name:
        await bot.send(ev, '你想听什么呀?', at_sender=True)
    else:
        music_name = ''.join(music_name)
        song_list = await search163(music_name, result_num=5)
        if song_list:
            key = f'{ev.group_id}-{ev.user_id}'
            temp[key] = {}
            temp_ts[key] = datetime.datetime.now()
            # _music = MessageSegment.music(type_=_type, id_=_id)
            msg = ['我找到了这些~!']
            for idx, song in enumerate(song_list):
                msg.append(
                    f'{idx}. {song["name"]} - {song["artists"]}'
                )
                temp[key][str(idx)] = song
            msg.append('=' * 13)
            msg.append('发送[选择]+序号来听歌吧~')
            await bot.send(ev, '\n'.join(msg), at_sender=True)
            last_check[str(ev.group_id)] = datetime.datetime.now()
            last_check[cd_key] = datetime.datetime.now()
        else:
            await bot.send(ev, '什么也没有找到的说OxO')


@sv.on_prefix(('搜qq音乐', '搜QQ音乐'))
async def search_qq_music(bot, ev):
    cd_key = f'cd-{ev.group_id}-{ev.user_id}'
    if cd_key in last_check:
        intervals = datetime.datetime.now() - last_check[cd_key]
        if intervals < cool_down:
            await bot.send(ev, f'人家很忙，请{(cool_down - intervals).seconds}秒之后再点歌哦~')
            return
    music_name = []
    for msg_seg in ev.message:
        if msg_seg.type == 'text' and msg_seg.data['text']:
            music_name.append(msg_seg.data['text'].strip())
    if not music_name:
        await bot.send(ev, '你想听什么呀?', at_sender=True)
    else:
        music_name = ''.join(music_name)
        song_list = await searchqq(music_name, result_num=5)
        if song_list:
            key = f'{ev.group_id}-{ev.user_id}'
            temp[key] = {}
            temp_ts[key] = datetime.datetime.now()
            # _music = MessageSegment.music(type_=_type, id_=_id)
            msg = ['我找到了这些~!']
            for idx, song in enumerate(song_list):
                msg.append(
                    f'{idx}. {song["name"]} - {song["artists"]}'
                )
                temp[key][str(idx)] = song
            msg.append('=' * 13)
            msg.append('发送[选择]+序号来听歌吧~')
            await bot.send(ev, '\n'.join(msg), at_sender=True)
            last_check[str(ev.group_id)] = datetime.datetime.now()
            last_check[cd_key] = datetime.datetime.now()
        else:
            await bot.send(ev, '什么也没有找到的说OxO')


@sv.on_prefix(('搜migu', '搜migu音乐', '搜咪咕音乐'))
async def search_migu_music(bot, ev):
    await bot.send(ev, '咪咕音乐的搜索接口已经失效了哦')


async def search_music(music_name: str) -> typing.Union[list, dict]:
    result = []
    song_list = await search163(music_name)
    if song_list:
        result += song_list
    song_list = await searchqq(music_name)
    if song_list:
        result += song_list
    return result
