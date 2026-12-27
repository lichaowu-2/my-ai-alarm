# 调整 my-ai-alarm 1.0.2

[English](ADAPTING.md) · [用法](../README.zh-CN.md)

| 文件 | 职责 |
| --- | --- |
| alarm.py | 命令行、本机客户端、自检和服务生命周期 |
| model.py | 校验、存储、版本和本地日历计算 |
| engine.py | 看表、续响、手机切换和再睡状态 |
| sound.py | 备词、生成提示音、逐轮音量和恢复策略 |
| platform_io.py | 进程锁、外部命令、播放、设备、混音器、电源检查和登录启动 |
| web.py | 本机 HTTP、请求来源校验和操作分发 |
| index.html | 布局、表单、每秒查询和停止操作 |
| words.json | 双语界面和出厂叫醒词 |
| config.example.json | 新数据目录的默认配置 |
| tests/ | 离线 unittest 测试 |

## 常改的地方

改数据目录的 config.json，按 UTF-8 保存后重启。language 选 zh 或 en。phrases 用四个字符串数组，只支持 {time}、{date}、{weekday}、{label}。含未知占位的整句跳过，用 check 找出来。每轮把当组可用的句子全部念完，轮次多了停在最后一组。

rounds 是轮数（1–500），interval_minutes 是间隔（1–1440 分钟），levels 是三个起始百分比（1–100），boost 是临时系统音量（40–100）。只配一轮时使用起始音量。

voice 可填 `["my-voice", "--wav", "{out}"]`。程序须可信，从标准输入读取 UTF-8，成功退出前写好 16 位 PCM WAV。参数不经过 shell。timeout 为每次合成或手机命令的超时秒数（1–120）。避免会留下后台子进程的包装脚本。Windows 上第一项必须是 .exe，.bat、.cmd 和脚本文件会被忽略，run 和 check 会指出来。路径写完整，因为登录启动时的工作目录不一样。phone_start 和 phone_stop 也一样。空数组用系统语音。device 填 devices 列出的输出名，留空用默认。

在 index.html 改 CSS，在 words.json 改文案。用户文字用 textContent 显示。闹钟、活动状态和历史在同一事务保存。改日历规则要一起看 upcoming 和 occurrences。跳过绑定本地日期，夏令时缺失的钟点取之后第一个有效分钟，重复钟点取第一次。

## 不能改坏的五件事

1. 永远尝试出声。保留生成提示音、系统语音回退和备用播放器。
2. 停要立刻停。取消排队的播放，核对响铃编号，失败的控制请求不能补发。
3. 读不出不等于没有闹钟，保留验证过的副本。
4. 超过两分钟的错过不补响。
5. 先完整解析参数，不认识的参数不能响。

运行 `python -B -m unittest discover -v`，另做[手工验收](MANUAL.zh-CN.md)。

你可以自己加其他语言的叫醒词。
