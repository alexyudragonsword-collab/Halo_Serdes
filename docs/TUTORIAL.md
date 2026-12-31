# 上手教程:从 Touchstone 到 KP4 裕量

十分钟走完一件最常见的事:**手里有一份背板的 S 参数,想知道 PAM4 在这条信道上离 KP4 门限还有多远。**
先在桌面 GUI 里走一遍,再给出等价的脚本。每个数字都是照着这份教程实跑出来的(2026-12-30,
`main` 之上;时域引擎 100 万符号,两个引擎合计在四核桌面上约 10 秒)。

各视图的完整说明在 [`GUI.md`](GUI.md) 和 [`GUI_tour.md`](GUI_tour.md),按任务查脚本用法在
[`USAGE.md`](USAGE.md);这里只走一条线。

```bash
pip install -e ".[gui,jit,fec]"
halo-serdes-gui            # 浏览器打开 http://127.0.0.1:8050/
```

用例:**26.5625 GBd PAM4(53.125 Gb/s 一条 lane)**,信道是仓库自带的
`TEC_Whisper42p8in_Meg6_THRU_C8C9.s4p`(42.8 英寸 Megtron-6 背板直通,测到 40 GHz),
接收机用 ADC + DSP 架构。

---

## 1. 从一个接近的预设出发

顶栏 **Preset** 选 `PAM4 224G ADC (106 GBd)`。它带来 ADC + DSP 接收机(8 bit / ENOB 6.5 的 TI-ADC、
FFE 4+10、1 抽头 DFE、Mueller-Müller CDR)和 `engine: both` —— 时域和统计两个引擎都跑,后面要靠它们互相核对。

左侧链路点 **Link & run**,把 **Symbol rate [GBd]** 改成 `26.5625`。顶栏的推导值跟着变:
UI 37.647 ps、Nyquist 13.281 GHz、Data rate 53.12 Gb/s。

## 2. 换上 Touchstone 信道

点 **Channel**,**Kind** 选 `touchstone`,**Touchstone file** 框里点一下,下拉里是随程序带的三份文件,
选 `data/channels/TEC_Whisper42p8in_Meg6_THRU_C8C9.s4p`(也可以直接填自己文件的路径)。

框下面那行小字是程序对这份文件的判断,**跑之前先看它**:

![信道](figures/tutorial/01_channel.png)

| 框下写的 | 意思 | 怎么办 |
|---|---|---|
| `0–40.0 GHz · -27.6 dB at Nyquist` | 文件读得进来,频带盖住了 Nyquist,这就是这条链路在 Nyquist 处的插损 | 可以跑 |
| `ends at 15.0 GHz, below Nyquist (53.1 GHz): nothing passes above the file's band`(橙色) | 文件的测量频带不到 Nyquist。模型对频带以外的传输取零 —— 照样能跑出眼图和 BER,但那是"带外信号全被抹掉"的链路 | 降符号率,或换一份测到 Nyquist 以上的文件 |
| `file not found: …`(红色) | 路径不对。相对路径从程序的数据目录和启动目录找 | 填绝对路径,或从下拉里选 |
| `cannot read this file: …`(红色) | 不是 Touchstone,或端口数不支持 | 见下 |

**用自己的文件时**:4 端口文件按单端处理,程序自己转成差分直通;端口顺序是 1→2、3→4 还是 1→3、2→4
由 **Advanced** 里的 `renumber` 自动判断;8 / 12 / 16… 端口的多 lane 文件用 `lane` 选哪一对;
端接阻抗是 `zs_diff` / `zl_diff`(默认差分 100 Ω)。

## 3. 运行,读结论

按右上角 **▶ Run**。进度条走完后停在 **Verdict**:

![结论](figures/tutorial/02_verdict.png)

- **Pass · 2.2× below the threshold** —— 对 KP4 RS(544,514) 的 FEC 前门限 2.19e-4(FEC 后 1e-15)。
  这个倍数取自时域引擎数出来的 BER。
- **Time domain: pass — 1.0e-4 (198 errors)**:时域引擎在约 199 万比特里数到 198 个误码。
- **StatEye: pass — 1.2e-4**:统计引擎拿时域收敛出的 FFE 抽头,解析地算同一条链路。
- **Time / StatEye 0.86×**:两个引擎差 14 %。本项目的纪律是两者应在 2× 以内;在这个范围里,
  结论不依赖于信哪一个。按偏悲观的统计引擎算,裕量是 2.19e-4 / 1.16e-4 = **1.9×**。

所以答案是:**这条 42.8 英寸背板在 26.56 GBd 下过 KP4,BER 裕量约 2 倍**。2 倍不算宽 ——
往下三步是把这个数看牢。

> 运行条上方若出现一条橙色横幅(例如上表第二行那句话的完整版),那是这次运行的警告,先读它。

## 4. 这 2 倍换算成 FEC 后是多少

**Studies → FEC**(不用再跑,它直接用这次运行的 BER):

![FEC](figures/tutorial/03_fec.png)

FEC 前 1.0e-4 → KP4 之后 **6.0e-21**;蓝线(KP4)与 1e-15 目标线的交点就是门限 2.19e-4。
曲线在门限附近很陡:FEC 前 BER 翻一倍,FEC 后要差好几个量级 —— 这就是为什么 2 倍的 BER 裕量不能当成很多。

## 5. 198 个误码够不够下结论

一次时域运行是一组噪声和一颗"芯片"(ADC 各 lane 的失调、增益、skew 都由种子决定)。
**Studies → Draw spread → ▶ Run** 换八个种子各跑一小段:

![种子散布](figures/tutorial/04_draw_spread.png)

八个点散在 1.5e-5 到 2e-4 之间,合并(实线)约 9e-5,统计引擎(虚线)1.2e-4。读法:看**合并线**与虚线,
不看单个点;两条线在 2× 内,和第 3 步的结论一致。单看某一个种子,可以比门限低一个量级,也可以贴着门限。

## 6. 裕量不够时往哪看

把同一条链路推到不过 —— 符号率改成 `28` 再 Run:Nyquist 14 GHz 处插损从 −27.6 dB 变成 −29.0 dB,
两个引擎都读到约 5e-4,结论变成 **Fail**。只多了 1.4 dB 插损就翻过门限,和第 4 步"曲线很陡"是一回事。
然后在 **Diagnose** 里按链路顺序看:

- **Channel**:Nyquist 处插损、脉冲响应和各 UI 光标上的 ISI。第一眼该看的就是插损变了多少。
- **Equaliser**:运行结束时 FFE / DFE 的抽头。DFE 抽头顶在限幅上,或 FFE 最外侧的抽头仍然很大,说明均衡器对这条信道不够长。
- **Dual-engine**:两个引擎的浴盆叠在一起。它们分开超过 2×,先别信结论,看 [`GUI.md`](GUI.md) 里对这一页的说明。
- 改完参数再 Run,在 **Compare** 里把两次运行并排(运行条上点 ☆ 把想留的那次钉住)。

**Studies** 里的 *Sweeps / Reach* 和 *AMI / COM* 的损耗扫描改的是解析信道的长度,Touchstone 信道没有长度可改,
这两页会直接写明"Not available for this run"。要扫损耗,把 **Kind** 换回 `analytic` 调 `length_m`。

## 7. 等价的脚本

```python
from halo_serdes.channel import ChannelModel
from halo_serdes.config import apply_overrides, load_config
from halo_serdes.engine import run_time_link
from halo_serdes.engine.statistical import run_statistical
from halo_serdes.fec import fec_threshold, pre_to_post_fec_ber

cfg = apply_overrides(load_config("configs/pam4_224g_adc.yaml"), {
    "symbol_rate": 26.5625e9,
    "channel.kind": "touchstone",
    "channel.file": "data/channels/TEC_Whisper42p8in_Meg6_THRU_C8C9.s4p",
})
ch = ChannelModel.from_config(cfg)
print(f"Nyquist {cfg.f_nyquist / 1e9:.2f} GHz, 插损 {ch.loss_at(cfg.f_nyquist):.1f} dB")

t = run_time_link(cfg, channel=ch)                       # 时域:接收机自己收敛出均衡
s = run_statistical(cfg, channel=ch,                     # 统计:拿时域收敛的 FFE 去对
                    ffe_taps=t.ffe_taps, ffe_pre=cfg.rx.ffe.n_pre)
kp4 = fec_threshold("kp4")
print(f"时域 {t.ber.ber:.2e}({t.ber.n_errors} 个误码)  统计 {s.ber:.2e}  时域/统计 {t.ber.ber / s.ber:.2f}x")
print(f"KP4 门限 {kp4:.2e}:裕量 {kp4 / max(t.ber.ber, s.ber):.1f}x,FEC 后 {pre_to_post_fec_ber(t.ber.ber, 'kp4'):.1e}")
```

```
Nyquist 13.28 GHz, 插损 -27.6 dB
时域 9.96e-05(198 个误码)  统计 1.16e-04  时域/统计 0.86x
KP4 门限 2.19e-04:裕量 1.9x,FEC 后 6.0e-21
```

从仓库根目录运行(相对路径 `data/channels/...` 从当前目录找;文件不在时,报错会写明是 `channel.file`
以及去哪个目录找过)。ADC 接收机上统计引擎**必须**拿到 FFE 抽头 —— 它自己不做均衡,
不给抽头算出来的是未均衡信道的 BER。

## 8. 手机上

Android 版走的是同一套共用层(`halo_serdes_app`),步骤相同:**Channel file** 卡片里
"Bundled with this build" 列着同样三份文件,或用 **Choose file…** 从手机存储导入;选中后卡片先给出
文件频带、这份配置的 Nyquist 和 Nyquist 处插损,频带不到 Nyquist 时用红字写明,确认后点
**Use this channel** 才写进配置。运行、结论和 FEC 投影与桌面读法一致。
