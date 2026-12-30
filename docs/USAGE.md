# Halo_Serdes 使用指南 / Usage Guide

按**任务**组织,而不是按模块。每段都是可直接粘贴运行的最小代码。
模块级细节看各模块 docstring;能力全景看 [`../README.md`](../README.md);
交互式操作看 [`GUI.md`](GUI.md);第一次用,先走一遍 [`TUTORIAL.md`](TUTORIAL.md)(从 Touchstone 到 KP4 裕量)。

> 所有片段假设已安装:`pip install -e ".[gui,fec,jit,test]"`

---

## 目录

1. [配置:一切的起点](#1-配置一切的起点)
2. [跑一条链路](#2-跑一条链路)
3. [三个引擎怎么选](#3-三个引擎怎么选)
4. [读结果](#4-读结果)
5. [换信道](#5-换信道)
6. [参数扫描](#6-参数扫描)
7. [串扰](#7-串扰)
8. [COM 与合规评估](#8-com-与合规评估)
9. [抖动:注入、分解、容限](#9-抖动注入分解容限)
10. [MLSD 与 1+D 预编码](#10-mlsd-与-1d-预编码)
11. [FEC 投影](#11-fec-投影)
12. [IBIS-AMI 模型](#12-ibis-ami-模型)
13. [定点与 RTL 出口](#13-定点与-rtl-出口)
14. [性能与内存](#14-性能与内存)
15. [常见问题](#15-常见问题)
16. [光互联:LPO / CPO 作为同一条链](#16-光互联lpo--cpo-作为同一条链)
17. [DSP 发端:DAC 与驱动器压缩](#17-dsp-发端dac-与驱动器压缩)
18. [接收端部分响应(PR)整形](#18-接收端部分响应pr整形)
19. [TI-ADC 校准(后台 / 前台)](#19-ti-adc-校准后台--前台)
20. [功耗估计(pJ/bit)](#20-功耗估计pjbit)
21. [共享时钟的 lane 间 skew 预算](#21-共享时钟的-lane-间-skew-预算)

---

## 1. 配置:一切的起点

框架里**没有全局状态**,一切由一个 frozen dataclass `LinkConfig` 决定 ——
引擎、GUI、COM、RTL 参数导出全部读它。

```python
from halo_serdes.config import LinkConfig
from halo_serdes.config.loader import load_config, dump_config, apply_overrides

cfg = load_config("configs/pam4_224g_adc.yaml")     # 从 YAML
cfg = LinkConfig()                                   # 或库默认(16 GBd NRZ)
```

改配置用 `dataclasses.replace`(frozen,不能就地改)或 dotted-path 覆盖:

```python
import dataclasses as dc
cfg2 = dc.replace(cfg, sim=dc.replace(cfg.sim, n_symbols=200_000))

# 等价、更简洁的写法:
cfg2 = apply_overrides(cfg, {"sim.n_symbols": 200_000,
                             "rx.ffe.n_post": 12,
                             "rx.cdr.kp_shift": 6})
dump_config(cfg2, "my_run.yaml")                     # 存回 YAML
```

**非法值会当场报错**,而不是在引擎深处炸掉:

```python
LinkConfig(osr=-4)      # ValueError: osr must be >= 1 sample/UI, got -4
FfeConfig(adapt="lsm")  # ValueError: ffe.adapt must be one of ['lms','none','wiener']
```

内置配置在 `configs/`:`nrz_16g_ms`、`nrz_32g`、`pam4_32g_ms`、
`pam4_224g_adc`(106.25 GBd 主锚点)、`pam4_224g_112g_adc`(112 GBd 压力档)、
`pam4_deep_lr_adc`、`pam4_112g_adc_mismatch`(TI 失配)、`nrz_28g_analytic`。

**调制格式**(`modulation`,2026-10-15 起四选一):`nrz` / `pam4` / `pam6` / `pam8`。
`cfg.n_levels`(2 / 4 / 6 / 8)与 `cfg.bits_per_symbol`(1 / 2 / 2.5 / 3,只有 PAM6 是小数)是只读属性,
码型比特数走 `core.mapping.bits_needed()`。PAM4 与 PAM8 用 Gray 码;PAM6 把 5 bit 装进两个符号(36 对里去掉 4 个角对,
`tx.pam6_map: corner32`,表与贪心规则在 `core/mapping.py`),外层电平出现 1/8、内层 3/16,统计引擎按这个占用加权。
`prbsNq` / `prqs10` 是 PAM4 的符号码型,pam6 / pam8 用比特码型(`prbs13` 等)。混合信号包络(`ms_envelope()`)四种格式都由示例 12
标定:舒适区 / 绝对极限 PAM6 30 / 32.5 Gb/s(12 / 13 GBd)、PAM8 24 / 33 Gb/s(8 / 11 GBd),硬上限 30 GBd 不分格式
(2026-10-17 前 pam6 / pam8 只警告"未核实")。448G/lane 的格式比较见 `examples/46`、
`cairn/448G调制格式.md`。R_LM 与 TDECQ 自 2026-10-22 起对 PAM6 / PAM8 也算(`tx.rlm` 压所有内电平;`tdecq(n_levels=, level_probs=)`),但那是本项目的约定 ——
802.3 只定义 PAM4;PAM6 的 OMA 取两符号串(corner32 没有三连外电平),见 `analysis/tdecq.py` 模块说明。

---

## 2. 跑一条链路

```python
from halo_serdes.engine import run_time_link

res = run_time_link(cfg)
print(res.summary())
# n=195000  BER=1.763e-03 (7/3970)  SER=2.015e-03  slicer SNR=19.1 dB
```

复用信道模型可以省掉重复的 S 参数处理(扫描时必做):

```python
from halo_serdes.channel import ChannelModel
ch = ChannelModel.from_config(cfg)          # 一次
for c in variants:
    run_time_link(c, channel=ch)            # 复用
```

---

## 3. 三个引擎怎么选

| 引擎 | 调用 | 速度 | 给你什么 | 什么时候用 |
|---|---|---|---|---|
| **时域 MC** | `run_time_link` | 慢 | 逐符号动态:CDR 牵引、自适应轨迹、眼图、真实 BER | 需要动态行为、或验证统计引擎 |
| **统计 StatEye** | `run_statistical` | 快 | BER(φ) 浴盆、统计眼、可外推到 1e-15 | 扫描、低 BER 尾部、合规评估 |
| **静态快评** | `run_static_link` | 最快 | 固定均衡下的 BER/SNR | 信道可行性粗筛 |

```python
from halo_serdes.engine.statistical import run_statistical
from halo_serdes.engine import run_static_link

stat = run_statistical(cfg, channel=ch)
print(stat.ber, stat.best_phi)          # 接收机实际采样相位处的 BER(浴盆最低点在 stat.extras['ber_min_phase'])
```

**双引擎交叉校验**是本框架的核心纪律 —— 纯 LTI + AWGN 下两者应在 2× 内:

```python
t = run_time_link(cfg, channel=ch)
s = run_statistical(cfg, channel=ch)
print(f"stat/time = {s.ber / t.ber.ber:.2f}x")     # 期望 <2
```

时域引擎的 MC BER 是 `res.ber.ber`(`BerResult` 带置信信息),
统计引擎的是 `stat.ber`(浮点)。

---

## 4. 读结果

`SimResult` 的主字段:

```python
res.ber            # BerResult: .ber, .n_errors, .n_checked, .error_idx
res.ser            # 符号错误率 (float)
res.slicer_snr_db  # 判决器输入 SNR —— ADC 架构的主指标
res.n_symbols      # 计入统计的符号数(已扣除 warmup)
res.ffe_taps       # 收敛后的 FFE 抽头 (ADC 架构)
res.dfe_taps       # 收敛后的 DFE 抽头
res.eye_data       # 折叠眼迹线 (collect_eye=True 时)
res.y_slicer       # 判决器输入采样
res.extras         # 诊断字典,见下
```

`extras` 里按架构提供:

| 键 | 架构 | 内容 |
|---|---|---|
| `phase_track` | 两者 | CDR 恢复相位序列 |
| `levels` / `main_cursor` | 两者 | 判决电平、主光标;mixed-signal 的 `levels` 是跑完的电平(dLev 自适应,`dfe.level_adapt`,默认 `sign_sign`,只在 DFE 自适应时跑),`levels0` 是起点 |
| `settle` / `train_end` / `warmup` | 两者 | 启动状态机分界 |
| `ser_slicer` / `mlsd_resid` | 两者 | MLSD 前的原始基线、残余光标 |
| `cycle_slips` / `slip_at` | 两者 | 计分时找到的整 UI 周跳次数与位置(计分后判决序号);BER 按段重对齐计,不读成 0.5 |
| `w_dfe_hist` / `n_ave` | mixed-signal | DFE 抽头收敛轨迹 |
| `pd_hist` | mixed-signal | 鉴相器输出 |
| `lane_ser` / `adc` / `q_hist_head` | ADC | 逐 lane SER、ADC 模型、码字直方 |
| `jitter_budget` | 两者 | 逐级抖动预算(`collect_jitter=True`) |

---

## 5. 换信道

**Touchstone(实测/仿真 S 参数)**:

```yaml
channel:
  kind: touchstone
  file: data/channels/TEC_Whisper42p8in_Meg6_THRU_C8C9.s4p   # 随仓库带的三份之一
  lane: 0            # 8/12/16… 端口文件里选 lane
  renumber: true     # 自动检测 1<->3 端口错序
  zs_diff: 100.0     # 差分端接
  zl_diff: 100.0
```

(2026-12-30 更正:上面的文件名此前写的是 `whisper42p8in_thru.s4p`,仓库里没有这个文件。)

两件事在跑之前要知道(2026-12-30):

- **文件频带要盖住 Nyquist。** `interp_s2p` 对文件测量频带以外的传输取零(反射按端点外推、封顶 1):
  用只测到 15 GHz 的文件跑 106 GBd(Nyquist 53 GHz),照样出眼图和 BER,但带外信号全被抹掉,
  `ch.loss_at(cfg.f_nyquist)` 是 `-inf`。GUI / 手机在字段下和运行警告里写明这件事
  (`halo_serdes_app.config_bridge.channel_status(cfg, read=True)` 给出同一句话);脚本里自己核一下
  文件的最高频点。
- **相对路径从当前目录找。** 文件不在时报
  `channel.file not found: '…' (looked in '…'; give an absolute path, or one relative to where the program was started)`。

**解析 RLGC**(参数化扫描用,没有文件依赖):

```yaml
channel:
  kind: analytic
  length_m: 0.20
  rdc: 5.0
  r_skin: 2.0e-3     # R(f) = rdc + r_skin*sqrt(f)
  loss_tangent: 0.012
  n_freq: 8192
```

看信道本身:

```python
ch = ChannelModel.from_config(cfg)
print(f"Nyquist 插损 {ch.loss_at(cfg.f_nyquist):.1f} dB")
il = ch.insertion_loss_db()        # 全频段
h  = ch.impulse(cfg.dt)            # 冲激响应
p  = ch.pulse(cfg.dt, cfg.osr)     # 脉冲响应(取 ISI 光标用)
```

---

## 6. 参数扫描

扫描的通用模式:**复用 channel、用统计引擎、只改要扫的字段**。

```python
import numpy as np, dataclasses as dc
from halo_serdes.engine.statistical import run_statistical

bers = []
for peak_db in np.arange(0, 12, 1.0):
    c = apply_overrides(cfg, {"rx.ctle.peak_db": float(peak_db)})
    bers.append(run_statistical(c, channel=ch).ber)
```

扫信道长度(reach 阶梯)时信道会变,必须重建:

```python
for L in np.linspace(0.1, 0.4, 10):
    c = apply_overrides(cfg, {"channel.length_m": float(L)})
    cm = ChannelModel.from_config(c)                 # 长度变了,要重建
    print(cm.loss_at(c.f_nyquist), run_statistical(c, channel=cm).ber)
```

参考示例:`12`(包络扫描)、`18`–`21`(深 LR 杠杆)、`08`(定点位宽墙)。

---

## 7. 串扰

**写进配置**(推荐,铁律 1):`LinkConfig.crosstalk` 描述受扰 lane 的串扰环境,两个引擎(以及 COM)都从它建 aggressor:

```python
from halo_serdes.config import CrosstalkConfig, AggressorConfig

cfg = dataclasses.replace(cfg, crosstalk=CrosstalkConfig(
    n_fext=2, n_next=2, coupling_db=-34.0, spread_db=2.0, seed=1,   # 一组合成 lane(aggressor_bank)
    skew_ui=0.25,              # 同步 lane:比受扰晚 0.25 UI 发
    # ppm=100.0,               # 准同步 lane:时钟差 100 ppm,相位一直漂(skew 不再起作用)
    aggressors=(AggressorConfig(kind="fext", file="xtalk.s8p", victim_port=1, aggressor_port=4),)))
t = run_time_link(cfg)          # 时域:注入
s = run_statistical(cfg)        # 统计:同一组 aggressor
```

YAML 里同名(`crosstalk:` 下一组键,`aggressors:` 是映射的列表);表单有 bank 那几项(`aggressors` 只在 YAML)。
`crosstalk.seed` 是串扰自己的种子:耦合的 lane 间散布(`spread_db`)与各 aggressor 的数据都由它定,**不随 `sim.seed` 变** ——
多种子扫(`seed_spread` / Draw spread)换的是受扰链路的噪声与芯片,串扰那一份每个种子相同;要连串扰一起抽,同时换 `crosstalk.seed`(2026-11-05 审计)。
`ppm` 0 是同步 lane:受扰在每个耦合脉冲的同一个相位上采样,代价随 skew 变得很厉害(示例 44 的三条链路在 8 个 skew 上差 9.0–32.5×)。
`ppm` ≠ 0 是准同步 lane(各自参考时钟):时域按 aggressor 自己的速率保持它的符号,受扰轮流看到每个相位;统计引擎对相位求平均
(要求一次运行扫过整 UI:`sim.n_symbols × |ppm| × 1e-6` < 1 时会警告)。准同步时统计 / 时域 0.78–0.93×(2026-10-31 bang-bang 增益与鉴相噪声按边沿样本建、DFE 误码链加 p3 之前 0.76–0.94×;2026-10-30 冲激按 ISI 尾巴截断前 0.73–0.94×;2026-10-27 DFE 误码传播计入 FFE 着色之前 0.70–0.94×;2026-10-24 码型-相位因子计入串扰方差;之前当日一度 0.70–1.00×),时域 BER 是同步各 skew 平均的 0.86–0.97(示例 44)。
静态引擎不注入串扰,配置里有串扰时报错;带重定时器的拓扑是三条链路,配置的串扰说不清属于哪一段,也报错。

**API 入参**:一个 `XtalkAggressor` 对象**同时**驱动时域和统计两个引擎,保证一致;显式给出时**替换**配置里的串扰(两者都有时警告):

```python
from halo_serdes.channel import synthetic_aggressor, aggressor_bank, icn_rms

fext = synthetic_aggressor("fext", -28.0, cfg.ui, cfg.dt, modulation="pam4", seed=1)
next_ = synthetic_aggressor("next", -30.0, cfg.ui, cfg.dt, modulation="pam4", seed=2)

t = run_time_link(cfg, channel=ch, xtalk=[fext, next_])           # 时域:注入波形
s = run_statistical(cfg, channel=ch,
                    xtalk_pulses=[a.pulse(cfg.osr) for a in (fext, next_)])
```

两个引擎在受扰 lane 自己的采样相位上看串扰(ADC 收端在 FFE 之后);aggressor 比受扰晚多少发由 `XtalkAggressor.skew_s` 给
(同步 lane 的 lane 间 skew,秒,≥ 0,取最近的采样点),两个引擎同用。串扰代价随 skew 变得很厉害(4 个 aggressor 的例子里 4.7–32×),
扫 skew 用 `dataclasses.replace(a, skew_s=x * cfg.ui)`。准同步 lane 给 `XtalkAggressor.ppm`;统计引擎要看到 ppm 就传
`run_statistical(cfg, xtalk=[...])`(aggressor 本身),`xtalk_pulses` 只带脉冲、按同步 lane 算。
aggressor 发受扰 lane 的调制格式:PAM6 发 corner32 对流(外层电平 1/8、内层 3/16),统计引擎的 aggressor ISI PDF、`icn_rms` 与 COM 的 σ_XT
按同一占用(二阶矩 0.4;2026-10-17 前按 6 电平均匀,0.467,两引擎读高 1.1–1.3×)。

**多 lane 环境**(N 个 FEXT + M 个 NEXT,逐 lane 独立数据与耦合抖动):

```python
bank = aggressor_bank(4, 4, -30.0, cfg.ui, cfg.dt, modulation="pam4", base_seed=1)
print(f"ICN = {icn_rms(bank, cfg.osr, modulation='pam4')*1e3:.1f} mV rms")   # ~sqrt(N)
```

从多端口 Touchstone 提取真实耦合:

```python
from halo_serdes.channel import import_xtalk
agg = import_xtalk(ntwk, victim_out=1, aggressor_in=0, dt=cfg.dt, f_max=40e9)
```

---

## 8. COM 与合规评估

两个实现,同一个 `ComAdapter.compute` 接缝:

```python
from halo_serdes.io import Com93a, NativeCom

# 忠实 IEEE 802.3 Clause 93A/178A:EQ 网格按 FOM 优化、DFE 抽头由光标经 b_max 导出、
# A_ni 从卷积后的干扰+噪声 PDF 在目标 DER 处读取
r = Com93a().compute(ch, cfg, xtalk_pulses=[a.pulse(cfg.osr) for a in bank])
print(r.summary())          # COM=..dB (A_s, A_ni; σ_ISI σ_XT σ_N σ_J)
print(r.detail["ctle_peak_db"], r.detail["sample_phase"])   # 优化结果

# 透明的行为级 RSS 图(快、易读,非标准)
NativeCom().compute(ch, cfg)
```

调参数用 `ComParams`:

```python
from halo_serdes.analysis.com import ComParams, compute_com
compute_com(ch, cfg, params=ComParams(target_der=1e-5, n_dfe=2, b_max=0.85,
                                      ctle_peak_grid_db=(0, 3, 6, 9, 12)))
compute_com(ch, cfg, params=ComParams(rx_ffe=(4, 10)))   # 指定 Rx FFE;rx_ffe=None 关掉
```

- **参考接收机按架构**:mixed-signal 是 93A 的 CTLE + DFE;ADC 是 178A 式 CTLE + 波特间隔 Rx FFE + DFE,
  FFE 大小默认取 `rx.ffe`(`ComParams.rx_ffe="auto"`)。每个相位上 FFE 抽头按 MMSE 解:DFE 覆盖的后光标不算误差,
  接收噪声与串扰经抽头放大一并计入(否则无噪声时 FFE 会迫零)。`r.detail["rx_ffe_taps"]` 给出所选抽头。
  Rx FFE 的抽头上限(178A 限前光标)不建(2026-11-03 更正:可选了 —— `ComParams(ffe_pre_tap1_max=, ffe_post_tap1_max=, ffe_tapn_max=)`,
  COM 工具的名字,各是 `|w_k| / w_main` 的上界;默认不加,因为 802.3dj 178A 的表值在这里取不到(IEEE 站点被代理拦截),
  公开的工作幻灯片里各稿不同 —— 按你核对的那一稿传。约束不起作用时读数不变;起作用时按主抽头固定、其余抽头框住重解 MMSE。
  示例:0.35 m 的 53 GBd PAM4 测试链路无约束时第一前光标 −0.56,限到 0.3 COM 降 1.9 dB)。
  同样的三个值也可以写在配置里(`com: {ffe_pre_tap1_max: 0.7, ...}`,2026-11-03 起),GUI / 手机表单 Equaliser 一栏的 "COM reference receiver" 组(只在 adc_dsp 下显示)就是它;`ComParams` 里给了的以 `ComParams` 为准。
- **噪声 σ_N**:`rx.noise_rms`,ADC 架构再按功率加上量化噪声(与统计引擎同一式,`adc_noise_sigma`)。
- 2026-10-05 前 ADC 架构的 COM 也按 93A 接收机算、且不含量化噪声:各 ADC 预设读 −6…−9 dB(链路实际能跑);
  现在 4.6–19.8 dB。mixed-signal 不变。

---

## 9. 抖动:注入、分解、容限

**注入**(Tx 侧,`TxConfig`):

```yaml
tx:
  clock:             # 发送时钟(见 docs/clock_profile.md)
    kind: white      # white | profile
    rj_ui: 0.005     # 随机抖动 sigma [UI]
    sj_ui: 0.05      # 正弦抖动幅度 [UI]
    sj_freq: 10.0e6  # 正弦抖动频率 [Hz]
    dcd_ui: 0.01     # 占空比失真 [UI]
```

时域引擎把这几项逐沿加到发端波形的边沿上。统计引擎里发端的 `rj_ui` 不是采样时刻抖动:
每个边沿各自移动,经过信道成了跟着跳变走的噪声 —— 按被采符号的前后邻居分箱、它自己的
两个边沿按阶跃响应精确算、其余线性化,逐相位(`engine/stat_noise.py::tx_edge_jitter`)。
相位轴上的 RJ 模糊只剩接收端时钟的。白噪钟的 `sj_ui` / `dcd_ui` 统计引擎不建(2026-11-02 更正:2026-11-01 起建了 ——
SJ 按环路留下的 `A |E(f)|` 按反正弦抹在采样相位上,bang-bang 的增益与噪声按摆幅取;DCD 自身两沿按符号 ±一半、其余线性化;
超过环路斜率上限约 0.4 时线性化不再成立,见下面 JTOL 一段与 ROADMAP P2 #45)。混合信号的
bang-bang 环路在任何时钟下都在猎(预设上 0.02–0.06 UI),白噪钟也按 CDR 模型算它自己的游走
(发端 RJ 进检测器的边沿噪声,PAM4 按跳变类别),平滑时 DFE 停在读点的抽头(2026-10-15,
ROADMAP P2 #27;此前白噪钟不建 CDR,陡浴盆上读低到 0.1–0.5×)。ADC 收端白噪钟仍不建
Mueller-Muller 环路(它自己的噪声在预设上 0.0001–0.006 UI)。

**PLL 相噪剖面时钟**(`kind: profile`):用 pll_simulator 导出的 L(f) + 杂散表合成
*有色*的逐沿时间偏移,代替"一个 `rj_ui` 数字"。格式与单位约定见
[`docs/clock_profile.md`](clock_profile.md);随库附带 `data/clock_profiles/` 下七个
JSSC 基准 PLL 的剖面。

```yaml
tx:
  clock:
    kind: profile
    file: data/clock_profiles/bench_wu19_spll_frac_52m_6p253g.yaml
    # f0_hz: 6.253e9     # 可选:覆盖文件里的载波(只改相位→秒的换算,不改曲线)。只用于"另一个时钟、同样的 dBc/Hz";
    #                    # 倍频 / 分频后的时钟不能这样做(曲线也要动 20·log10 N,只改载波会差 N 倍),读倍频剖面 —— docs/clock_profile.md
    # sj_ui: 0.02        # 三项白噪抖动仍可叠加在剖面之上(例如做 JTOL)
```

```python
from halo_serdes.tx.clock import ClockProfile
prof = ClockProfile.load("data/clock_profiles/bench_wu19_spll_frac_52m_6p253g.yaml")
prof.rms_jitter_s(1e5, prof.f0_hz / 2)       # 剖面连续部分在某频带上的 RMS 抖动 [s]
```

> 旧写法 `tx.rj_ui` 等四个字段仍能加载(loader 自动迁到 `tx.clock.*`),
> 但新写的配置请直接放在 `tx.clock` 下。

**剖面时钟经过 CDR**:时域引擎直接跑环路;统计引擎用 `cdr/linear.py` 的线性化环路
算出"环路追不上的剖面功率 + 环路自身噪声"作为采样时刻抖动 σ,代替 `rj_ui` 模糊
(双引擎在 1/f² 时钟下 BER 仍在 2× 内;模型假设清单在 `engine/statistical.py` 顶部)。
σ 按**一次 `sim.n_symbols` 长的运行**算:剖面放在运行的谱线 k/(N UI) 上、环路从静止起步、取时域计分的窗口 ——
欠阻尼的环路(示例 31 的 kp_shift 8–9,误差响应在 1.1 MHz 附近尖峰 8–16×)在 20 万符号里振铃不起来,稳态比运行大 1.4–1.7×。
稳态另报在 `sol.sigma_steady_ui`,超过运行的 1.25× 时警告:更长的运行、在用的链路看到的是它。平滑时 DFE 停在锁定点的抽头,
σ 小于两个样本时曲线在样本之间也算(2026-10-15,ROADMAP P2 #28;此前用稳态、每相位重新适应的读法,对时域 0.24–1.42×,现在 0.66–1.40×)。
PAM4 的判决门限也停住(时域的电平定下后不动;放在接收机设电平的相位 —— ADC 在读点,混合信号在脉冲峰值,ROADMAP P2 #30);ADC 的 LMS FFE 沿定时导数跟走一部分游走,作为环路旁的跟踪路径进模型
(`sol.ffe_track`,每次环路更新 n_lanes·mu·λ')。示例 31 kp 4–9、两种剖面、FFE `mu` 0–1e-2 对时域 0.68–1.61×(2026-10-15,ROADMAP P2 #29;
`mu` 1e-2 时此前 ~12×)。

```python
from halo_serdes.analysis.cdr_tracking import cdr_tracking_error_s
res = run_time_link(cfg, channel=ch)                 # kind: profile 的配置
err = cdr_tracking_error_s(cfg, res)                 # 恢复时钟 − 发送时钟,逐判决 [s]
st = run_statistical(cfg, channel=ch)
sol = st.extras["clock_loop"]                        # 环路模型:k_pd、带宽、未追踪 σ、自噪声 σ、阻尼比 damping
x, p = st.extras["sampling_density"]                 # 混合信号带环路:读数用的采样相位分布(相位 [UI]、密度 [1/UI];ADC / 无环路为 None)
xu, m = st.extras["detector_curve"]                  # 鉴相器均值曲线 M(u),分布由它的势 −∫M 决定(2026-10-21,ROADMAP P2 #32)
print(err.std() * 1e15, sol.sigma_ui * cfg.ui * 1e15)   # 实测 vs 模型 [fs];一个种子,慢游走下单种子能差 3×,比多种子的系综
print(sol.sigma_steady_ui * cfg.ui * 1e15)           # 环路振铃起来后(更长的运行)
prof.scaled_to_rms(200e-15, f_lo=cfg.symbol_rate / cfg.sim.n_symbols).save("x_200fs.yaml")
```

剖面在环路带宽内的漂移速率接近 `kp` 时 BB-CDR 会失锁(周期滑移),统计引擎会给出
`slew-limited` 警告 —— 这时线性模型不再描述内核在做什么。线性化阻尼比 `kp·√(k_pd/ki)/2` 低于 0.25 时也报警
(NRZ 16G 预设 kp_shift 7 时 0.34 锁住,8 时 0.17 滑周):bang-bang 增益随误差涨而降,欠阻尼的环路振铃到滑周,定点模型看不出来。
混合信号带环路的统计读数不再按高斯平滑:bang-bang 鉴相器饱和,采样相位 2σ 外是指数尾、晚侧更重(`cdr.linear.bb_stationary_density`,
RMS 仍是线性模型的 σ),深 BER 比高斯平滑高一到两个量级(ROADMAP P2 #32)。NRZ 带 DFE 时读数再乘一个码型-相位因子(`extras["pattern_phase"].factor`):
短串之前的长反向串既把环路投晚、又把短串的数据样本拉向反向电平,相位与数据不独立;每个历史类的相位分布取环路投票链(带积分路径)的不动点(ROADMAP P3 #13–#16),NRZ 16G 12 / 15 / 18 mV 1.35 / 1.18 / 1.05×、10–6 mV 0.8–1.35×(低噪声下小于 1:引擎平稳分布的尾巴比环路重);PAM4 不乘(2026-11-02 更正:bang-bang 增益与鉴相噪声按边沿样本建、鉴相按 DFE 前原始数据样本的符号判跳变之后,因子之前的读数升、因子降 ——12 / 15 / 18 mV 1.21 / 1.06 / 0.97×,10 / 8 / 6 mV(RJ 0.025 / 0.019 / 0.015 UI)1.26 / 1.15 / 0.93×;带因子的读数对内核 0.91 / 1.00 / 1.05×,8 mV 0.96×,ROADMAP P2 #38 / #44)。(2026-12-27 更正,文档漂移审计:上面的因子是 2026-11-02 的。联合读数改用接收机自己的 DFE、补了错后符号 / 窗外历史 / 持有抽头的位置(2026-12-26)和投票看得见出窗符号(2026-12-27)之后,12 / 15 / 18 mV 是 1.11 / 1.00 / 0.93×,10 / 8 / 6 mV 是 1.15 / 1.08 / 0.95×;带因子的读数对时域(重跑到 32 / 8 / 4 种子 × 160 万)0.95 / 0.97 / 1.02×,8 mV 1.21×(73 个错),ROADMAP P2 #45。)**统计引擎是随机数据的模型**:对独立随机码元的时域 18–6 mV 0.88–1.09×;时域默认的 PRBS31 在自由运行 NRZ bang-bang 链路的深处错得多 1.03–10×(PRBS 的递推落在环路的记忆长度上,各阶差一个量级以上,PAM4 32G 1.2×),深处两引擎对比时时域要喂独立码元(`run_time_link(cfg, symbols=…)`)。`examples/31` 用三个 200 fs
时钟(白噪 / SSPLL / CPPLL)扫 `kp_shift`,出 BER、眼高、残余抖动实测与模型的对照表。

**接收端采样时钟**(`rx.clock`,与 `tx.clock` 同一个 `ClockConfig`;默认理想,全零):
两个内核把它逐符号加到环路相位上再采样,CDR 追踪的是两只时钟之差;统计引擎把两份剖面
经同一条 `|1−H|` 相加功率。`dcd_ui` 对采样时钟无意义,忽略。

```yaml
rx:
  clock:
    kind: profile
    file: data/clock_profiles/bench_dadalt03_cppll_311m_2p488g.yaml
    # rj_ui: 0.003     # 或只给白噪采样抖动
```

**不经文件的活桥**(桌面,需 `pip install "halo-serdes[pll]"`,手机构建不含):

```python
from halo_serdes.io.pll_bridge import profile_from_preset, profile_from_analysis
prof = profile_from_preset("bench_wu19_spll_frac_52m_6p253g")   # 函数内 import pllsim
prof = profile_from_analysis(pll.analyze(f=profile_grid(pll.cfg.fout)))  # 或直接给 AnalysisResult
prof.save("my_pll.yaml")                                          # 之后照常走 file
```

**逐级分解**(需要重复码型,≥4 个周期,如 `prbs7`):

```python
res = run_time_link(cfg, channel=ch, collect_jitter=True)
from halo_serdes.analysis import format_jitter_budget
print(format_jitter_budget(res.extras["jitter_budget"], cfg.ui))
# 逐级(tx / chnl / ctle)给出 ISI / DCD / Pj / Rj 与 TJ@1e-12
```

**抖动容限 JTOL**(二分搜索每个频率下可容忍的 SJ 幅度):

```python
from halo_serdes.analysis import jitter_tolerance, jtol_mask
import numpy as np
freqs = np.logspace(6, 8.5, 12)
j = jitter_tolerance(cfg, freqs, ber_threshold=1e-3, channel=ch)
print(j.summary())              # 低于 CDR 环带宽平坦,高于则 ~20dB/dec 滚降
mask = jtol_mask(freqs)         # 通用合规模板
# 深门限走统计引擎(2026-11-01 起它建白 SJ:环路留下的 A|E(f)| 按反正弦抹在采样相位上)
j6 = jitter_tolerance(cfg, freqs, ber_threshold=1e-6, engine="statistical")
# 几个门限共用一组运行(每个频率的读数给所有门限夹区间;几何二分 + Illinois),GUI / 手机的 "JTOL (deep BER)" 用它
from halo_serdes.analysis import jitter_tolerance_levels
j6, j12 = jitter_tolerance_levels(cfg, freqs, (1e-6, 1e-12))
```

统计引擎的 SJ / DCD 对时域(独立码元):224G ADC 0.85–1.01× / 0.79–0.87×,PAM4 32G 0.61–0.85× / 0.30–0.56×
(DCD 那两个数是短运行:时域的 slicer 电平要 1e5–1e6 码元才落到 DCD 的偏移上,200 万码元只数收敛之后 0.96 / 1.15×,2026-11-01),
NRZ 16G 在带宽以上 0.26–0.65× / 0.86–0.90×(读低在猎振尾部,ROADMAP P2 #45)。
(2026-12-26 更新:NRZ + DFE + bang-bang 下,单个周期不超过 1024 个符号的 SJ 音现在驱动码型-相位链本身。
统计引擎不告警的点上,16 mV 0.75–1.18×(原 0.39–1.06×)、12 mV 0.70–1.47×(原 0.21–1.00×)、20 mV 0.77–0.97×;
**预设的 3 mV 下 0.19–0.65×,原来是 0.00–0.39×** —— 也就是此前这个预设的深门限 JTOL 在环路带宽附近和以上明显偏乐观:
1e-6 门限的容限读数(6 次二分的粗读数)60 / 150 / 300 MHz 从 0.23 / 0.12 / 0.09 UI 降到 0.10 / 0.07 / 0.07 UI,仍偏乐观
(时域在 150 MHz、0.075 UI 已是 4.5e-6)。耗时不变。
同日再更新:有音时联合读数改用接收机自己的 DFE —— sign-sign 环路在链的联合分布上停下的抽头(比锁定点游标高 0.9–2.4 mV,与时域一致),
加上每个码型类自己的连错(3 mV 下每个新错后面跟 0.9 个,原来按 0.3 个算)。对 8 种子 × 100 万码元(原来的对照是 40 万码元,
抽头还没停稳,少数 10–30 % 的错):16 mV 0.95–1.17×(改前 0.73–1.02×)、12 mV 0.82–1.14×(0.56–0.75×)、6–8 mV 0.68–1.59×(0.32–0.86×)、
**预设的 3 mV 0.77–1.09×(0.28–0.49×)**;时域有种子周跳的两点 0.52–0.57×。1e-6 容限 60 / 150 / 300 MHz 现在是 0.09 / 0.06 / 0.06 UI。
低噪声(远端游标 RSS 超过噪声一半)时带音的一次运行约慢 30 %。
**无音的读数没动,且在深处偏高 1.3–2×**:预设(3 mV)统计读 2.3e-8,时域 7.65 亿码元 9 个错(1.2e-8);8 mV + 0.019 UI RJ 读 1.29×(73 个错)。
所以 BER 对 SJ 幅度的曲线在"无音 → 有音"处有一个台阶(3 mV ×1.8、16 mV ×1.08),小幅度音的读数落在这个偏高的底上 —— 0.075 UI 以上才是上面那些对照。ROADMAP P2 #45。
同日第三次更新(更正上两行):**无音的读数也改用接收机自己的 DFE**,并补了三样时域里量得到的东西(错后那个符号的条件余量、窗外历史的均值、持有抽头的位置)。
无音对时域现在是 20 / 16 / 12 mV 1.01 / 1.10 / 1.03×、8 mV + 0.019 UI RJ 1.17×(改前 1.02 / 1.16 / 1.14 / 1.29×),28 / 36 mV 1.02 / 1.05×(0.95 / 0.92×);
`dfe.adapt = "none"` 与自适应的 DFE 无音时读数从此不同(12 mV:自适应是持有的 1.07×,时域 1.088×)。**预设的 3 mV 没有变好**:2.7e-8(改前 2.3e-8),时域 9.1 亿码元 11 个错(1.2e-8)。
带音的读数没动,所以**台阶还在,且在 8–20 mV 比上面写的大**:0.002 UI 的音对无音 ×1.75 / 1.56 / 1.43 / 1.22 / 1.12(3 / 8 / 12 / 16 / 20 mV)—— 偏高的是小音那一侧;
要看小幅度 SJ(约 0.05 UI 以下)的影响,以无音的读数为准。
2026-12-27 更新(更正上面"带音的读数没动"、"台阶还在"与"以无音的读数为准"):**台阶去掉了**。有音时补了两样对时域量过的东西 ——
每个边沿各自的音偏移(被采符号的后沿不在它前沿的偏移上:带宽以下错处的余量少 0.6–0.7 mV,带宽以上是几 mV 的散布)、投票看得见已经出窗的符号 ——
无音读数里那三样也就带到了有音上。0.002 UI 的音对无音现在 ×1.02–1.04(3–20 mV),BER 随 SJ 幅度连续上升(预设:0.01 / 0.02 / 0.05 UI ×1.33 / 2.12 / 15.7),小幅度 SJ 的读数可以直接用。
对时域(0.05–0.125 UI 的 15 个长参考)几何平均 0.89×、0.67–1.39×(改前 0.96×、0.68–1.59×:均值低了 7 %,散布小了);对 40 种子的参考 3 mV 0.86 / 1.03 / 0.92×(150 / 300 / 1000 MHz)、
8 mV 0.73 / 1.12×(150 / 600 MHz)、12 mV 0.90×(150 MHz)。**3–8 mV 在 150 MHz 及以下仍偏低(0.67–0.76×)**,深门限 JTOL 在环路带宽附近仍偏乐观;预设的 1e-6 容限 60 / 150 / 300 MHz 仍是 0.09 / 0.06 / 0.06 UI(同一搜索网格)。
无音的读数因第二样高了 0.2–6 %(预设 2.7e-8 → 2.8e-8)。有音的一次运行在低噪声下变慢:14 → 24 s,20 MHz 25 → 59 s(同日更正:这两组是有别的任务在跑时量的,安静时 8.8 → 14.4 s、14.2 → 40.2 s;随后提速到 7.9 / 16.3 s,读数不动 —— `cairn/DSP发端与PR.md` §49)。ROADMAP P2 #45。
2026-12-30 更新(更正上面"预设的 3 mV … 时域 9.1 亿码元 11 个错(1.2e-8)"的倍数):时域参考加长到 19.9 亿码元 31 个错(1.56e-8,区间约 0.9e-8–2.4e-8),**预设无音的统计读数 2.84e-8 是它的约 1.8×**(不是 2.3×)。读高的来源拆清了、模型没改:约 18 % 是相位网格(0.5 个采样一格)上的数值误差 —— 噪声越低越大,3 / 4 / 6 / 8 mV 分别约 15 / 14 / 10 / 6 %,12 mV 以上不到 1 %;其余是环路走晚处的投票看不见已出窗的符号(与上面"3–8 mV 在 150 MHz 及以下偏低"是同一个缺口,方向相反)。**读法**:无音、噪声 8 mV 以下、BER 1e-7 以下的统计读数按"偏高到 2×"用;要定数时跑时域(这个预设要 1e9 码元量级才有二十来个错)。`cairn/DSP发端与PR.md` §50。)环路要跟的音快过约 0.4 倍斜率上限、
或相位误差 RMS 过 0.1 UI 时统计引擎告警 —— 线性化的环路到此为止:NRZ 16G 在 0.41 处周跳;NRZ 28G 到 0.96 都没周跳,
但 0.80 处统计读 1.4e-5、时域 6.7e-4(2026-11-01)。那一段曲线以时域为准;`stat_loop.tone_slew_limit_ui` 给出各频率的这条线
(GUI 的深门限 JTOL 画成虚点线)。

---

## 10. MLSD 与 1+D 预编码

两者都是**配置开关**,引擎端到端处理:

```yaml
rx:
  mlsd:
    kind: viterbi      # none | sliding | viterbi
    memory: 2          # 网格里的残余后光标数(状态数 = n_levels^(memory + PR 受控光标数))
    state_memory: 2    # 可选:降状态网格(DFSE),状态只记最近 K 个符号,其余光标按各幸存路径的判决反馈;不设 = 全网格
    seq_len: 4         # sliding 的平方误差窗
precode: true          # 1/(1+D) mod-N 预编码(N = cfg.n_levels:2 / 4 / 6 / 8)
```

**降状态网格(`state_memory` = K)**:网格跨 L = PR 受控光标数 + `memory` 个光标,全网格 N^L 个状态(PAM4、1 + aD + bD²、
memory 2 时 256)。K < L 时状态只记最近 K 个符号(N^K 个),后 L − K 个光标用每条幸存路径自己的判决减掉
(decision-feedback sequence estimation,Duel-Hallen & Heegard 1989)。K = L(或不设)就是原来的全网格,逐判决相同。
统计引擎按"两条路径在降状态网格里合并前"累计的距离算(长 n 的错误事件只计差的前 n + K 个样本),幸存路径的反馈错误不计。
选 K:示例 42 在 224G LR 上量过,K = PR 受控光标数(delta 目标取最小的 1)时 reach 与全网格相同或只差 ≤ 0.07 dB,21 抽头与 3 抽头
FFE 都如此。(同日原记"PR 目标配 3–7 抽头的短 FFE 时统计引擎偏悲观 1.8–10.7×,以时域为准";已修,见下文统计引擎一条。)
定点模式(`numeric.mode: fixed`)跑 bit-true 的降状态检测器(`dsp/fixed_viterbi.py` 的 `run_fixed_dfse`:期望字 = 状态部分的未舍入表 + 各反馈光标按电平的未舍入份额,统一舍入一次;K = L 时与全网格逐判决相同),`rtl/dfse_mlsd.sv` 逐位对照。(2026-10-11 首版只有浮点,定点模式拒绝 K < L;同日补上。)

sliding 检测器**修正接收机自己的判决**(DFE / PR 逐符号判决),只建模一个后光标(残余的第一光标,PR 下是目标的 a);
三光标 / 四光标 PR 目标(1 + aD + bD² [+ cD³])配 sliding 会被拒,用 viterbi。独立调用 `post_detect(..., "sliding")` 时不给 `dec0`
就从"把该后光标反馈掉"的判决起步。(2026-10-08 前它丢掉传入的判决、从忽略该光标的切片起步:1 + 0.5D 目标下
SER 从 2e-5 变 3e-2,示例 27 里不如 DFE;见 CHANGELOG。)

**网格的光标从哪来**:时域引擎在接收机实际采样点拟合 —— 判决器样本对它们携带的线路符号做最小二乘(按 `score` 的方式跨周跳重对齐),
前光标与网格之外的光标一起拟合再丢掉,主光标的增益保留;浮点与 bit-true 的 Viterbi / DFSE / sliding 都用它。检测器对信道的了解是理想的
(此前用的是仿真器自己的脉冲模型,读在脉冲峰值上;FFE 只有主抽头时 MM-CDR 不锁在峰值,模型的第一后光标 −0.086 对实际 +0.06,
Viterbi 反比 slicer 多 7 倍误码;有 DFE 时模型还把 DFE 之后的光标放到了网格的延迟 1、2 上。2026-10-12 起改为拟合,`cairn/DSP发端与PR.md` §21)。

```python
res = run_time_link(cfg, channel=ch)
print(res.ser, res.extras["ser_slicer"])      # MLSD 后 vs 原始判决器基线
print(res.extras["mlsd_resid"])               # MLSD 工作的残余光标(实际采样点拟合的,对主光标归一)
```

**什么时候有用**:MLSD 只在**有残余 ISI** 时有收益。若 FFE/DFE 已经把眼睁开
(残余 ~1e-3),它无事可做甚至略添噪。它的价值是"少花均衡硬件、用序列检测换回来"。

**预编码的取舍**:截断 DFE 错误突发,代价是孤立符号错误**精确翻倍**
(1+D 解码把一个错误摊到相邻两个符号)。突发主导时才划算。

统计引擎按匹配滤波器界折算 MLSD 增益,与时域实测在 2× 判据内一致。
渐近增益闭式解:

```python
from halo_serdes.dsp.mlsd import mlse_gain_over_dfe_db
mlse_gain_over_dfe_db([1.0, 1.0])      # 3.01 dB (1+D duobinary)
```

---

## 11. FEC 投影

```python
from halo_serdes.fec import pre_to_post_fec_ber, concatenated_post_fec_ber

pre_to_post_fec_ber(2.4e-4, "kp4")            # KP4 (544,514,t=15)
pre_to_post_fec_ber(1e-5, "kr4")              # KR4 (528,514,t=7)
concatenated_post_fec_ber(1e-3, 255, 5)       # 级联内码 + KP4 外码
```

真实编解码(需要 `galois`,`pip install -e ".[fec]"`):

```python
from halo_serdes.fec import rs_kp4
rs = rs_kp4(); cw = rs.encode(msg); dec, n_err = rs.decode(cw_with_errors)
```

投影公式只需 scipy;只有真实编解码才需要 galois。

**误码成串时**:上面的投影假设比特误码互相独立。PR 目标 + Viterbi(还有预编码)的误码成串,一串误码落进 RS 码的哪几个符号、
哪几个码字,取决于 lane 怎么复用到 FEC lane、码字怎么交织 —— `fec/interleave.py` 按映射把一次时域运行的误码位置算到
(码字, RS 符号),按事件率 × 实测事件足迹外推帧错误率(复合泊松),再给出"帧错误率等于二项投影在其门限处的值"的
pre-FEC BER:

```python
from halo_serdes.engine import run_time_link
from halo_serdes.fec import (BIT_MUX_2CW, SEQUENTIAL, SYMBOL_PAIR_4CW, FecLayout,
                             bit_errors, burst_profile, fec_threshold)

r = run_time_link(cfg)                                   # 时域引擎的 extras 带判决与参考符号
err, n_bits = bit_errors(r.extras["decisions"], r.extras["reference"])   # Gray 比特,MSB 在前
prof = burst_profile(err, n_bits, SYMBOL_PAIR_4CW)       # 误码分事件(间隔 ≤ 8 符号算一个)→ (码字, RS 符号)
prof.frame_error_rate()                                  # 本次 BER 下的复合泊松 FER
prof.threshold() / fec_threshold("kp4")                  # > 1:二项投影对这些误码偏悲观
prof.resample(rng).threshold()                           # 按事件 bootstrap,看事件数够不够
FecLayout(lanes=2, pcs_lanes=8, mux_bits=1, interleave=2, stagger=1)   # 自定义:8:1 比特复用、两码字
burst_profile_lanes([e0, e1, e2, e3], n_bits, BIT_MUX_2CW)   # 一组 lane 合起来:同一时刻各 lane 的错算一个事件
```

`SEQUENTIAL` 是单 lane、连续 10 bit 符号、不交织;`BIT_MUX_2CW` 仿 400GBASE-R(16 条 PCS lane 四条一组比特复用、两码字棋盘交织);
`SYMBOL_PAIR_4CW` 仿 200G/lane(符号对复用、四码字)。后两个按 802.3 资料的二手摘要建模,不是条文转录(`cairn/多lane建模.md`)。
要点:**RS 符号误码率低不等于 FER 低** —— t = 15 的尾部由每个码字里的簇大小决定。示例 43 量了五种收端 × 四种映射:
PR + Viterbi 在符号对复用 + 四码字下二项投影偏悲观(门限约 ×1.9),单 lane 连续映射与比特复用下偏乐观(×0.5 / ×0.25,8:1 比特复用 ×0.05);
1 抽头 DFE 用上之后误码也成串(每个事件约 3 个),方向相同、比 PR 还重(8:1 比特复用 ×0.02;2026-10-30 冲激按 ISI 尾巴截断前 ×0.01);DFE 抽头停在 0 时
(ROADMAP P1 #21 之前)它的误码是孤立的,映射几乎不影响它。假设:事件之间独立、事件率随 BER 线性缩放而足迹不变(所以要在门限附近量),
各物理 lane 统计相同且互不相关(串扰相关的误码不在内)。

---

## 12. IBIS-AMI 模型

三种后端,同一个 `AmiModel` 接口(Init / GetWave 双流):

```python
from halo_serdes.io import load_ami_model, build_reference_ami

# (a) 原生 FIR 参考模型 —— 零依赖
m = load_ami_model(taps=[-0.1, 0.8, -0.1], n_pre=1, sample_spaced=False)

# (b) 真实编译模型经 IBIS-AMI C ABI 执行 —— 需要 C 编译器
so, ami = build_reference_ami()                       # 现编译随仓库的参考 .c
m = load_ami_model(so_file=so, taps=[-0.1, 0.8, -0.1], n_pre=1)

# (c) 厂商模型 —— 需要 pyibisami
m = load_ami_model(ami_file="vendor.ami", dll_file="vendor.so")

res = run_time_link(cfg, channel=ch, tx_ami=m)        # 或 rx_ami=
```

**注意 `has_getwave`**:`True` 时引擎走 GetWave(时域块)流,`False` 时走
Init(LTI 冲激变换)流 —— 两者结果不同是正常的,不是 bug。
三个模型(`NativeFirAmi`、`AmiCModel`、`IbisAmiModel`)和 `load_ami_model` 都默认 `True`(厂商模型的
`GetWave_Exists` 为假时仍走 Init);对比两个模型时把它们放在同一条流上,改一个就两个一起改
(`has_getwave=False`)。2026-10-05 前 `AmiCModel` 默认 `False`,不显式指定的旧调用现在走 GetWave。

---

## 13. 定点与 RTL 出口

```yaml
numeric:
  mode: fixed
  adc_code:   {wl: 8,  fl: 0}
  ffe_weight: {wl: 10, fl: 8}    # DragonPHY2 流片位宽
  dfe_weight: {wl: 10, fl: 8}
```

定点数据通路重放 + 导出 RTL 比对向量:

```python
from halo_serdes.dsp.fixed_datapath import (
    run_fixed_datapath, dump_vectors, dump_sv_package,
)

# codes 是 ADC 码(整数),权重/电平是浮点;n_pre 为 FFE 前光标数
art = run_fixed_datapath(codes_int, w_ffe_float, w_dfe_float, levels_float,
                         n_pre=cfg.rx.ffe.n_pre, numeric=cfg.numeric,
                         code_fullscale=cfg.rx.adc.fullscale,
                         code_bits=cfg.rx.adc.n_bits)
# PR 链路(2026-11-03 起):pr=cfg.pr, pr_target=res.extras["pr_target"] —— 自适应后的目标,
# precode=cfg.precode —— 回放该接收机自己的判决器(减受控光标 / 预编码 1 + D 的合成电平),
# 与闭环 fixed_loop 同一套规则;之前直接拒绝
dump_vectors("vectors/", art)                # codes/权重/判决/输出 的 txt
dump_sv_package("vectors/dims.svh", art)     # 维度与移位量,RTL 与 Python 单源
```

一个可直接运行的完整例子见 `rtl/gen_vectors.py`。

与 SystemVerilog 实现逐位比对:

```bash
sudo apt-get install -y iverilog
bash rtl/run_lockstep.sh          # -> LOCKSTEP PASS  n=1985  errors=0
                                  # -> LOOP LOCKSTEP PASS  n=3000  errors=0
                                  # -> MLSD LOCKSTEP PASS  n=4000  flips=81  errors=0
                                  # -> VITERBI LOCKSTEP PASS  n=3000  states=16  errors=0
                                  # -> DFSE LOCKSTEP PASS  n=3000  states=4  fed back=2  errors=0
```

### 带 CDR 的定点闭环(`numeric.mode: fixed`)

`numeric.mode: fixed` 只对 `rx.arch: adc_dsp` 生效,lane 数要是 2 的幂(环路修正按移位除以 lane 数,RTL 里也是;24 / 48 lane 要的常数乘法不建)。
可以流式(`sim.stream`,2026-11-05 起;后台校准除外,见"长运行与流式")。引擎先照常跑浮点,然后从同一个起点、同样的初始(量化)权重和
训练日程,把整个数字后端用 int64 再跑一遍闭环:FFE、DFE、slicer、数据辅助训练、**整数 LMS**、MM 鉴相、环路滤波、
相位寄存器,相位插值码决定采样点(`dsp/fixed_loop.py`)。返回的 BER / SNR / 判决都是定点环路的,
`extras["fixed"]` 里有环路参数(`loop`)和逐符号记录(`record`:ADC 字、PI 码、slicer 值、判决)。

```yaml
numeric:
  mode: fixed
  pi_bits: 7              # 相位插值器每 UI 2^7 档
  phase_frac_bits: 24     # 相位寄存器在 PI 码以下的位数
rx:
  cdr:
    kp_shift: 7           # 环路增益 = 2^-kp_shift × (PD 的 LSB 换算到 UI 的移位)
    ki_shift: 15
```

- 输入字是 `2c + 1`(c 为 ADC 码):中点量化器的电平 (c + ½)·q_step,不丢半个 LSB;
- 增益全是移位:`kp_tot = kp_shift + round(log2(L / x_lsb))`,与浮点环路差在 √2 以内;
  `float_equivalent_gains()` 给出它**精确**对应的浮点增益,字长放宽时两者收敛(`tests/test_fixed_loop.py`);
- `rx.mlsd.kind: sliding` 在定点下跑整数版(`dsp/fixed_mlsd.py`):逐电平反馈表、残差平方右移
  `sq_shift` 后求和并饱和到 `numeric.mlsd_metric_bits`(默认 24)、margin 换算到度量 LSB;
  字长放宽时与浮点检测器判决一致。`viterbi` 同样有整数版(`dsp/fixed_viterbi.py`):期望值表、平方右移、
  度量饱和、每步减最小度量归一化,回溯为全程(硬件会截到固定深度,未建模);
- 整数 LMS:权重累加器比权重细 `numeric.lms_guard_bits`(默认 24)位,权重取其高位;步长是最接近
  `ffe.mu` / `dfe.mu` 的 2 的幂(换算到整数单位后),`float_equivalent_mu()` 给出精确对应的浮点步长。
  保护位太少时小更新被舍入成 0,环路就不再自适应;
- PR 目标(`pr.target`)在定点下同样是整数:1 + aD [+ bD² [+ cD³]] 减受控光标再切(a、b、c 是 `dfe_weight.fl` 小数位的字,
  `pr.adapt: lms` 时整数 LMS 跟踪),预编码 1 + D 走合成电平切片;sliding MLSD 的残差此时取目标的第一光标 a,起步判决是环路自己的;
- 不建模(直接报错):mixed-signal(DFE / CDR 是模拟的)、`sim.stream`、非 2 的幂 lane 数。

RTL 对照的是"ADC 字之后"的部分:`replay_digital()` 从记录的 ADC 字流重放数字后端,与闭环逐位相同;
`rtl/adc_dsp_loop.sv` 是它的独立 SV 实现,`run_lockstep.sh` 的第二段逐位比对 PI 码、slicer 值与判决。

---

## 14. 性能与内存

| 场景 | 实测 |
|---|---|
| 10⁶ 符号 @106.25 GBd,OSR16,ADC 架构 | ~8 s |
| 10⁶ 符号 @106.25 GBd,OSR32,ADC 架构 | ~12 s,峰值内存 ~0.9 GB |

- **numba 是性能层不是正确性层**:`HALO_NO_JIT=1` 走纯 Python 内核,结果一致但慢
  (CI 两条路径都跑)。首次调用有 JIT 编译开销,基准测试记得先热身。
- **内存**:默认引擎的波形全量驻留,随 `n_symbols × osr` 线性增长。长跑开 **`sim.stream=True`**:
  波形按块生成、接收机读滑动窗口,内存只剩每符号几十字节的记账数组(判决、相位、参考……)。

  | 10⁶ 符号,OSR32(峰值 RSS,含 ~180 MB 解释器 + numba) | 默认 | `sim.stream` |
  |---|---|---|
  | `PAM4 224G ADC (TI mismatch)` 预设 | 1.89 GB,16.1 s | 0.33 GB,4.9 s |
  | `NRZ 28G analytic (COM/xtalk)` 预设 | 1.89 GB,13.6 s | 0.31 GB,4.7 s |

  5×10⁶ 符号 NRZ @OSR16 流式:13 s,tracemalloc 峰值 0.70 GB(一条全长波形就要 0.64 GB)。
  光链路(PAM4 53 GBd、VCSEL + MMF 两段、ADC 架构)10⁶ 符号 @OSR16,tracemalloc 峰值:默认 0.77 GB / 33.7 s,
  流式 0.16 GB / 4.1 s,误码 17257 vs 17262(2026-10-06 同机测)。
  (上表的默认引擎峰值高于早先记的"0.9 GB":那是另一配置下的 tracemalloc / RSS 口径,本表四行同机同口径。)

  流式的代价:默认引擎的接收噪声限带(整段 FFT 砖墙)与发端单极点 `tx.bw`(整段 rFFT)是循环算子,每个输出样本
  依赖全部输入,没法分块。流式里换成等价的 FIR —— 噪声用**同一批白噪抽样**过 Kaiser 窗 sinc(居中、单位能量),
  单极点用统计引擎本来就用的 `TxPipeline.driver_response` —— 其余随机抽取(比较器失调、Rx 时钟、ADC 失配与噪声)
  一个不差。所以流式与默认是**同一个链路实例**,结果统计一致(SNR 差 < 0.1 dB、误码数在 Poisson 内,
  `tests/test_stream.py`),不逐位;流式内部,任意 `chunk_symbols` 逐位一致。
  光拓扑(两段 / 带 E/O 曲线的三段)、串扰注入、Init 流程的 AMI、`collect_jitter`、`collect_eye`(取波形开头)都能流式:
  光路各段本来就是线性卷积(`fft_filter`),换成 FIR 只差舍入;光电二极管噪声逐样本用**默认引擎同一批抽样**、σ 按该样本
  自己的功率;每个攻击者用自己的种子抽同样的符号、过耦合 FIR;`collect_jitter` 在波形流过时按块收集过零点
  (`analysis.jitter.CrossingCollector`,与整段计算逐位同),Tx 与纯信道两级各自再流一遍,接收端节点在加噪前抽头。
  不加 Tx 极点时 Tx 级的 TIE 与默认引擎逐位同,其余两级差在 FIR 舍入(1e-6 UI 量级)。
  定点闭环(`numeric.mode: fixed`,2026-11-05 起)也能流式:波形只流过一次,定点环路与浮点环路在同一个窗口上并排走
  (`timedomain._Lockstep`、`dsp/fixed_loop.FixedLoopRun`),接收机无噪声时与不流式的定点记录逐位同(ADC 字、PI 码、判决、终值权重)。
  只有 `adc.cal.mode: background` 例外:定点校准的增益步长按浮点运行的 ADC 输出功率定,流式要到结尾才知道 —— 直接报错。
  不支持(直接报错,不静默退回):AMI 的 GetWave 流程 —— `AmiModel.get_wave` 一次吃整段波形,没有分块协议,
  真实模型跨调用的状态也由模型自己管;Init 流程的模型并进冲激响应,照常流式。
- 扫描优先用 `run_statistical`,它不生成波形。

---

## 15. 常见问题

**BER 是 0 / SER 是 0** —— 符号数不够。0 错误只能给出置信上限
(`res.ber` 会体现);要测 1e-6 量级至少要 ~10⁷ 符号,或改用统计引擎外推。

**`mixed_signal arch ... exceeds the envelope` 告警** —— 超出经标定的产品级包络
(见 README「架构包络约定」)。可以继续跑(探索用),但结论不在支持范围内;
高速率请用 `rx.arch: adc_dsp`。

**自适应训飞 / 抽头发散** —— PAM4 高速下初始眼全闭,必须先 CDR 锁定再开自适应。
引擎已内置分阶段启动(`sim.cdr_settle` → `sim.train_symbols` → 判决导向),
训飞时先加大 `cdr_settle`、减小 `mu`。mixed-signal 的 DFE 抽头与判决电平默认在 bang-bang 环路的锁定点取初值
(`dfe.init: lock`;`cursor` 是脉冲峰值,2026-11-01 之前的做法;PAM4 32G 的 tap1 原来从 −0.017 起步、40 万码元才到 −0.029)。
DCD 这类起点不知道的电平偏移,按跟踪步长要 1e5–1e6 码元才收敛,短运行的 BER 混着过渡期:设 `dfe.train_gain`(训练段里电平步长的倍数,
默认 1)到 64,PAM4 32G 0.12 UI DCD 头 2.5 万码元 1.6e-4 → 3.0e-5、收敛后 2.7e-5 → 1.9e-5(只改初值 1.3e-4 / 2.7e-5);眼已闭合的链路上别开(SNR 会被带偏)。
或者跑长、用 `sim.warmup_discard` 跳过过渡段。

**统计引擎与时域差得远(>2×)** —— 检查是否引入了统计引擎不建模的非 LTI 环节
(TI 失配、MLSD、CDR 残余抖动)。这些在统计引擎里是**近似**,文档在
`engine/statistical.py` 顶部逐条列出。
(2026-11-03:TI lane 失配已建成白噪声,224G 6 个抽取 1.06–1.45×;ADC 削顶仍不建 —— ADC 输入最坏峰值超过半满量程时统计引擎发警告;
发端驱动非线性 `tx.drv_nl` 同样只警告,tanh P1dB 1 → 0.3 V 时 0.69 → 0.01×。数据见 `cairn/统计引擎非线性项.md`。)

**Touchstone 读不进来** —— `channel.kind` 要设 `touchstone` 且 `channel.file` 非空;
8/12 端口文件用 `channel.lane` 选 lane,端口错序交给 `renumber: true`(2026-11-03 起 16 端口及更多的 4 的倍数同样按每 lane 四个端口取)。

**`galois` / `skrf` / `pyibisami` 缺失** —— 都是可选依赖,缺了只影响对应功能
(真实 FEC 编解码 / Touchstone / 厂商 AMI 模型),核心链路不受影响。

---

## 16. 光互联:LPO / CPO 作为同一条链

`LinkConfig.topology` 把信道换成 **电段 A → E/O → 光纤 → O/E → 电段 B**;留 `None` 就是原来的电链路
(逐字节不变)。LPO、CPO、retimed 模块在阶段 1 只差两个电段的损耗,光路三个块共用。

```yaml
topology:
  seg_a: {kind: analytic, length_m: 0.08, rdc: 5.0, r_skin: 2.0e-3, loss_tangent: 0.012}
  optical:
    kind: vcsel_mmf          # none | vcsel_mmf | eml_smf
    f_r_hz: 22.0e9           # VCSEL 弛豫振荡频率;eml_smf 时是单极点 3 dB 带宽
    damping_hz: 30.0e9       # VCSEL 阻尼(γ/2π)
    er_db: 4.0               # 消光比 → 与 oma_dbm 一起唯一决定四个电平的光功率
    oma_dbm: -3.0            # OMA_outer(802.3db SR1 下限 −3 dBm)
    rin_db_hz: -140.0
    length_m: 100.0
    modal_bw_mhz_km: 4700.0  # OM4 EMB(vcsel_mmf 必填);EMB/L 是 −3 dBo 点(|H| = 0.5,电 −6 dB)
    # dispersion_ps_nm_km: -1.9   # eml_smf 必填;H = cos θ − α sin θ
    # chirp_alpha: 0.0
    responsivity_a_w: 0.7
    tia_bw_hz: 40.0e9        # PD+TIA 二阶 Butterworth
    tia_noise_pa_sqrthz: 12.0
    tz_ohm: 2000.0           # 只用于报告物理输出摆幅,仿真保持电尺度
    drv_ctle_db: 0.0         # LPO 模块驱动器 CTLE 峰化,dB;0 = 不插入;在 PD 噪声之前
    tia_ctle_db: 0.0         # TIA CTLE 峰化,dB;在 PD 噪声之后,与信号一起抬噪声
  seg_b: {kind: analytic, length_m: 0.08, rdc: 5.0, r_skin: 2.0e-3, loss_tangent: 0.012}
```

```python
cm = ChannelModel.from_config(cfg)      # seg_a × eo × fiber × oe × seg_b,带 cm.optical
cm.loss_at(cfg.f_nyquist)               # 相对"理想级联"的插损(两段理想电信道 = 0 dB,H = 0.25)
cm.optical.noise.sigma_per_level()      # 四个电平各自的 PD 节点噪声 σ(上电平最吵)
t = run_time_link(cfg, channel=cm)      # 两段卷积,光电二极管节点注入随功率变化的噪声
s = run_statistical(cfg, channel=cm, ffe_taps=t.ffe_taps, ffe_pre=cfg.rx.ffe.n_pre)
s.extras["level_sigma"]                 # 统计引擎实际用的每电平判决 σ
```

**尺度约定**:电波形不按光功率重标;`oma_dbm`/`er_db` 只决定噪声。到达光电二极管的直流外电平间距
对应光电流 R·OMA。噪声注入在 PD 电流节点(O/E 之前),所以 TIA 带宽决定噪声带宽,与 `osr` 无关。

**两引擎**:统计引擎每个发送电平一个高斯核,σ 取判决样本沿接收滤波器记忆的光功率二阶矩;
铁律 3 在 ER 3 / 4.5 / 6 dB 三点 2× 内(ADC PAM4 0.88 / 0.71 / 0.63,MS NRZ 0.92 / 0.84 / 0.86,
`tests/test_optical.py`)。剩余差来自每电平噪声其实是高斯尺度混合(σ 随 ISI 图样摆动),见
`cairn/光互联建模.md`。

**重定时(阶段 2)**:`topology.retimer: both` 在模块入口和出口各放一个重定时器,链路变成三段串联
(host TX → 段 A → 重定时 RX;重定时 TX → 光路 → 重定时 RX;重定时 TX → 段 B → host RX),
每段各自判决、下一段把上一段的判决当符号源重发(`symbols=` 入参,经 `tx/builder.py` 回到波形域),
端到端 BER 用 host 的判决对 host 自己的符号流打分;FEC 仍是端到端,模块里不终结。
光路段跑在 `sim.seed + 1`、段 B 在 `sim.seed + 2`(`cascade.segment_configs`):扫连续种子时,种子 s 的段 B 与种子 s + 1 的光路段共用
一串噪声与每链路抽取,多种子扫重定时链路时种子间隔取 ≥ 3(2026-11-05 审计)。

```yaml
topology:
  retimer: both            # none | both
  retimer_rx: {arch: adc_dsp, ctle: {peak_db: 3.0}, adc: {n_bits: 10, fullscale: 0.6}, ffe: {n_pre: 4, n_post: 12, adapt: lms, mu: 3.0e-5}}
  retimer_tx: {swing: 1.0}
```

```python
from halo_serdes.engine.cascade import run_cascade, run_cascade_statistical
r = run_cascade(cfg, statistical=True)   # 时域三段串联 + 每段统计 BER
r.ber.ber, r.ber_product, r.stat_ber     # 端到端实测 / 1 − ∏(1 − p_i) / 统计引擎同式
[s.result.ber.ber for s in r.segments]   # 每段
run_cascade_statistical(cfg).stat_ber    # 只用统计引擎(ADC 收端用 MMSE 起始 FFE),扫描用
run_time_link(cfg, symbols=my_symbols)   # 任何引擎都能接外部符号流(整数索引,不接波形)
```

注意全刻度:未重定时时 host RX 看到整条链(增益 0.25),重定时后每个 RX 只看一段电线(0.5)或光路(0.25),
`adc.fullscale` 要跟着设(预置 `pam4_100g_lpo_vcsel.yaml` 里 host 0.3、重定时器 0.6)。

**光路放在哪**:`topology.optics_placement: pluggable | co_packaged`(默认 `pluggable`)只给功耗模型看 —— 引擎只认段 A / B 的损耗,
CPO 的"短走线"要靠把段设短来表达;`co_packaged` 按共封装光引擎计价(见下文功耗一节)。表单里没有这个字段(应用不算功耗)。

**大信号曲线与 TDECQ(阶段 3)**:`topology.optical.li_compression`(0 = 线性)给 E/O 一条静态大信号曲线 ——
VCSEL 是二阶 L-I 带热翻转(压缩顶电平),EML 是指数型 EAM 吸收曲线(压缩底电平);两端外电平钉住,OMA / ER 不变,
内电平移动,`tx.rlm` 成为"驱动器设定",光域 R_LM 由曲线导出。曲线作用在 E/O 小信号输出上(Wiener 顺序),
时域引擎按样本过曲线;接收机按曲线后的电平切片(ADC DSP 自适应参考电平的行为)。统计引擎用同样的电平,再按
"当前符号 + 两个最近邻"的图样加上曲线对 ISI 的弯折(逐相位平移,`optical_stage.curve_pattern_offsets`);四条链路
c = 0…0.5 统计 / 时域 0.86–1.28×,在铁律 3 的 2× 内(只用稳态电平时 EML / NRZ 在 c = 0.5 读 0.30 / 0.40×)。
显式传 `level_sigma` 会绕过图样分箱,只剩稳态电平,发 warning。

```python
from halo_serdes.optical import optical_rlm, static_curve
optical_rlm(cfg.topology.optical)                 # 曲线导出的 802.3 R_LM(120D.3.1.2)

from halo_serdes.engine.optical_stage import transmitter_power
from halo_serdes.analysis.tdecq import tdecq
P, line = transmitter_power(cfg, include_seg_a=False, through_fibre=True)   # TP2 光功率 [W],含激光 RIN
r = tdecq(P, cfg.dt, cfg.symbol_rate, line)                                 # 100G/λ:5 抽头
r = tdecq(P, cfg.dt, cfg.symbol_rate, line, n_taps=15, pre_options=(1, 2, 3),
          f_ref_hz=53.125e9, dfe=True)                                      # 200G/λ(802.3dj:FFE15 + DFE1)
r.tdecq_db, r.oma_outer_w, r.er_db, r.rlm, r.ceq, r.taps, r.dfe_b
```

TDECQ 按 802.3 121.8.5:0.5×baud 四阶 Bessel-Thomson 参考接收机、抽头和为 1 的 T 间隔 FFE、0.45 / 0.55 UI
两个 0.04 UI 宽直方图、阈值 P_ave 与 ±OMA/3、OMA 取 7 个 3 / 6 个 0 连续游程中心 2 UI、目标 SER 4.8e-4
(Q_t = 3.414)、C_eq 噪声增益。理想眼 0 dB;理想发射机过参考接收机约 0.3 dB。GUI「Optical」页与 Android 的
「TDECQ」study 给出配置点与 ER / 激光带宽两条扫描(≥ 80 GBd 时自动带 DFE)。

`dfe=True` 是 802.3dj 在 D2.0 给 200G/λ 加的 1 抽头参考 DFE(条文被出口代理拦截,按任务组意见处理材料转述):
系数 0 ≤ b ≤ 0.3(未归一化),FFE 抽头和改为 1 + b(FFE 减 DFE 的低频增益仍为 1),OMA 与阈值取 FFE 输入处;
DFE 的判决用发送符号(无误码传播),噪声只经过 FFE,所以 C_eq 只算 FFE。闭式:只有一个后标 h 的眼,DFE 版 TDECQ =
10·log10(1 + h)、b = h(测试钉到 0.01 dB)。示例 34 的 EML(500 m SMF)上 DFE 省 0.09–0.93 dB,激光越慢省得越多,
最小带宽 34.6 → 29.8 GHz。

两项条文没拿到数值、只给了开关(默认都不加,示例 34 最后一节量它们会改变什么):

- `pre_post_limits=(lo, hi)`:802.3dj D2.1 后加的前后抽头差限制,按 lo ≤ (w(1) − w(−1))/w(0) − b(1) ≤ hi 执行(一份 2025 年 9 月的
  提案取 (−0.3, 0.15));结果里的 `pre_post` 总是报告这个值。示例 34 的 EML 上两种候选处处不起作用,TDECQ 不变;收紧到 ±0.05 才在
  慢激光上多 1–2 dB。逐抽头 w(i)/w(0) 上下限未建。
- `fiber_emulation_hz=f_A`:多模条款在 TP2 用一个 BT4"光纤仿真滤波器"代替最坏光纤(802.3db Table 167-12,VR / SR 不同),
  与 0.5×baud 参考接收机级联,只滤信号。示例 34 的 VCSEL:f_A 25.8 GHz 处过 SR1 的 4.4 dB,本模型的 100 m OM4 约当 25 GHz。

DR1 上限:基线 3.4 dB;"降到 3.0 dB"是 2025 年 9 月的提案(加 1T DFE 之后),是否采纳未核实 —— 若为 3.0 dB,示例 34 的 EML
最小带宽 29.83 → 33.72 GHz。

**模块均衡**:`drv_ctle_db` / `tia_ctle_db` 是 OIF CEI-112G-LINEAR 允许 LPO 模块驱动器与 TIA 各带的 CTLE(`afe.Ctle`,极点在 Nyquist
与 2×Nyquist,直流增益 1,OMA 不变;0 = 不插入)。位置决定一切:驱动器的在 PD 噪声之前,示例 32 上 100 m 处 16 dB 段 + host FFE 时
OMA 裕度 5.46 → 7.87 dB(6 dB 峰化);TIA 的在噪声之后,把噪声和信号一起抬,一律小亏(5.46 → 5.21 dB)。host 的 `tx.fir_taps` 同样在
噪声之前,作用相同。预加重会让 TP2 波形越过稳态外电平,示例 32 给出有 / 无激光器余量两个口径(`cairn/光互联建模.md` §6)。

**不做的**:功耗、重定时器内的 FEC 终结;AMI 模型与 `topology` 互斥(2026-11-03 更正:可以一起用了 —— AMI 模型是两端的主机 SerDes:
Tx 模型在段 A 之前(Init 并进第一段、GetWave 作用在发端波形),Rx 模型在段 B 之后(Init 看整条链路 —— 自适应模型按真实链路适应 ——
它施加的滤波器并进最后一段,光电二极管的噪声也经过它;GetWave 作用在接收波形)。统计引擎本来就不接 AMI)。
示例 `examples/32_lpo_vs_cpo.py`(同一光路,电段 4/8/12/16 dB,光纤长度扫到 reach,100 m 上比
CPO 与 LPO 的 OMA 裕度)、`examples/33_three_topologies.py`(LPO / retimed / CPO 同台 + 三杠杆表);
`examples/34_tdecq.py`(VCSEL 100G/λ 与 EML 200G/λ 的 TDECQ 对 ER / 激光带宽 / L-I 压缩,对着 802.3 上限);
GUI「Optical」页与 Android 的「Optical reach」study 用统计级联画同一张 reach 图。


## 17. DSP 发端:DAC 与驱动器压缩

发端是一条流水线(`tx/pipeline.py::TxPipeline`):符号域 **电平 → [PR 占位] → FFE → DAC → [发端噪声]**,一次显式 ZOH(带时钟边沿偏移),
波形域 **驱动器压缩 → 驱动器单极点**。所有引擎与分析入口都从它取发端波形,新字段默认全关,关着时逐字节等于以前。

```yaml
tx:
  fir_taps: [-0.06, 1.0, -0.12]
  fir_n_pre: 1
  dac_bits: 7              # 空 = 理想发端;每 UI 一个码,中升量化
  dac_fs: null             # 满量程峰峰值 [V];空 = swing × Σ|taps|(FFE 的峰值,不削峰)
  dac_thermo_msbs: 3       # 温度计解码的高位,其余二进制
  dac_unit_sigma: 0.02     # 单元电流失配 σ [LSB] → 静态 INL(端点修正);失配用独立随机流
  drv_nl: curve            # none | curve | tanh | cubic(Hammerstein:先压缩后 tx.bw)
  drv_compression: 0.1     # curve 的 c,与 optical.li_compression 同一定义(两端斜率比)
  # drv_p1db_v: 0.35       # tanh:单音 1 dB 压缩点的输入幅度
  # drv_oip3_v: 1.2        # cubic:输出三阶交调点幅度,y = x − 4/(3 OIP3²) x³
  noise_rms: 0.0           # 发端自己的噪声 [V rms],每 UI 一个白噪声加在 DAC 输出;0 = 关
```

```python
from halo_serdes.analysis.tx_metrics import tx_report
r = tx_report(cfg)           # 同边沿、理想 DAC + 线性驱动器作参考
r.sndr_db, r.rlm, r.dac_clipped
```

- **削峰不静默**:`dac_fs` 小于 FFE 峰值时 `dac_clipped` 计数,TX SNDR 随之下降;`train_tx_fir` 在有 `dac_fs` 时把 Σ|taps| 限在 `dac_fs / swing`。
- **统计引擎**把 DAC 折成每 UI 白噪 σ_q² = LSB²/12 + E[INL²],经 DAC→判决器的符号响应到 RX;驱动器压缩只在时域引擎里,统计引擎发 warning。
- **发端噪声(`noise_rms`)**:驱动器 / DAC 的热噪声,在驱动器极点与(光链路)调制器带宽**之前**,所以后面每一级都把它和信号
  一样整形 —— 与收端噪声(RIN、PD / TIA、`rx.noise_rms`,在带宽限制之后)正相反。独立随机流(`[sim.seed, 0x7E5]`),开它不挪
  任何别的抽取;`noise_rms: 0` 逐位等于没有这个字段。统计引擎把它与 DAC 的 σ_q 合并,经 DAC → 判决器的响应到 RX;有序列检测器 +
  PR 目标时,联合界的噪声自相关按两份方差加权:收端那份取自 FFE 抽头,发端那份是 DAC → 判决器逐 UI 响应的自相关。
  收端的起始求解(`pr.adapt: mmse` 的目标、LMS 的起点、起始 MMSE FFE;时域与静态引擎)把它当作 FFE 输入处的有色噪声
  (σ² × DAC → FFE 逐 UI 响应的自相关,Toeplitz)计入;DAC 的量化不计入,带 DAC 的链路起始解照旧。
  TX SNDR(`tx_report`)与光 TDECQ 都含它;`front_end_waveform(with_noise=False)` 不含。DCD 按含噪的相邻值判沿,
  噪声造成的伪沿两侧只差噪声那么一点,移动它对波形的影响可忽略。
- **COM 不含 DAC / 驱动器**:`analysis/com.py` 与 `NativeCom` 用 802.3 的参考发端。

示例 `examples/35_dsp_tx_sndr.py`:TX SNDR 对 DAC 位数 × 驱动器压缩(叠 6.02N + 1.76),以及示例 18 的信道扫描上
DAC 6 / 7 / 8 / 理想与 7 bit + 压缩的 reach。

---

## 18. 接收端部分响应(PR)整形

ADC 收端的 FFE 默认把脉冲均衡成 delta(只留主光标)。`pr.target = [1.0, a]` 让它均衡成 1 + aD:
第一个后光标保留为 a·主光标,由序列检测器(Viterbi)解掉,FFE 少反演信道、少放大噪声。

```yaml
rx:
  arch: adc_dsp            # 只有 ADC 收端能整形;mixed_signal + pr 在构造时就报错
  mlsd: {kind: viterbi, memory: 2}
pr:
  target: [1.0, 0.75]      # (1.0,) = delta(默认,逐位等于不设);1 + aD:a ∈ [0, 1];
                           # 1 + aD + bD²:[1.0, a, b],a ∈ [0, 2]、b ∈ [-1, 1];EPR4 即 (1, 2, 1)
                           # 1 + aD + bD² + cD³:[1.0, a, b, c],a ∈ [0, 3]、b ∈ [-1, 3]、c ∈ [-1, 1];E2PR4 即 (1, 3, 3, 1)
  at: rx                   # rx:收端 FFE 整形;tx:发端在 FFE 与 DAC 之前整形(见下)
  adapt: none              # none:用上面的 a;mmse:按起始脉冲解 MMSE 最优 a(更长的目标各光标一起解;主光标固定为 1);
                           # lms:从 mmse 的目标起,与 FFE 一起 LMS 跟踪 a(更长的目标每个受控光标都跟)(只限收端)
  mu: 2.0e-4               # adapt: lms 的步长(按平均符号功率归一,无量纲)
precode: false             # a = 1 时可配 1/(1+D):逐符号判决切 2N−1 个合成电平再 mod N,不传播
```

- **一定要配序列检测器**:`mlsd.kind: none` 时只有逐符号判决减 a × 上一判决(相当于理想 DFE 抽头),
  省下的噪声又还回去了;引擎发 warning。
- **接线**:LMS 期望值 = levels[x_s] + a·levels[x_{s−1}];DFE 从受控光标之后起;MM-CDR 读"样本 − a × 上一判决",
  锁定点与 delta 目标同(示例 18 信道上差 ≤ 0.0011 UI)。静态引擎与定点数据通路不支持 PR,直接拒绝。
  (更正 2026-11-03:定点开环回放 `run_fixed_datapath` 与 `rtl/ffe_dfe_datapath.sv` 接了 PR(两到四光标、预编码 1 + D),GUI / 手机的 Fixed point 研究页也放开;
  闭环定点 `numeric.mode: fixed` 与 `rtl/adc_dsp_loop.sv` 早就接了。静态引擎仍拒绝。预编码链路的字长墙按用户符号比较。)
- **统计引擎**:受控光标移出 ISI PDF;有序列检测器时 BER 是对交替误差事件的 union bound,噪声相关性取自 FFE 抽头
  (只看最小距离会乐观 2.5–20 倍)。一个检测器错误只算一次:各长度、两族、所有重叠起点的事件取并集,误码按检测器实际
  选中的那条分摊(简单求和会重复计,只扣相邻长度仍多算)。网格外的残余 ISI 按每个事件投影(d · ISI / |d|²,与噪声同样缩小),
  不再按单个样本的大小算 —— 短 FFE 留下的残余大,原来 3–7 抽头时悲观 2–12×。收端 / 发端 PR、两到四个光标与时域在 0.60–1.08×
  (BER 7e-5…2e-2;投影前 0.67–1.55×),3–7 抽头 FFE 上 0.95–1.53×(时域 Viterbi 的网格在实际采样点拟合,2026-10-12 起)。光链路上重叠权重按含光噪声的 SNR 抽样(2026-10-12 前只含
  接收端电噪声,事件看起来互不相交、并集退化成简单求和,发端 PR 悲观到 3×),示例 40 的链路上 0.83–1.44×。
  逐符号判决(减 a × 上一判决,错判会传给下一个)按误差马尔可夫链算,报在 `st.extras["ser_slicer"]`(对照时域同名键);
  `mlsd.kind: none` 时它就是 BER。与时域 0.8–1.6×(按理想抽头算曾乐观 2.7–4.1×);它对 LMS / CDR 的影响不建。
  有 PR 目标时相位网格以接收机的锁定点为中心(a > 1 的成形脉冲最大点不在主光标上;2026-10-10 前 a = 1.1 时读到下一个光标)。
  (2026-10-10 前只扣相邻长度的重叠:四光标手选 c < 0 的目标偏悲观到 2.09×,见 `cairn/DSP发端与PR.md` §13 / §14。)
  逐符号判决错得多了,MM-CDR 读的残差被带偏,时域环路周跳(例:(1, 1.4, 1.0, 0.4)、3 mV,时域 BER 0.16,统计 3e-3;冻结 CDR
  后两者 0.71×)。统计引擎不建环路漂走,但报 `st.extras["pr_loop_load"]`(逐符号 SER × 受控光标能量 Σc_k²)并从 0.08 起警告;
  6 个目标首次失效在 0.09–0.14(`cairn/DSP发端与PR.md` §15)。
  (2026-11-03 更正:0.08 是 PAM4 的阈值;阈值按格式的电平功率缩放,NRZ 0.016 —— duobinary 在负载 0.028 就周跳,按 0.08 不报。
  PAM4 + PR 而 `rx.cdr.pd_input: adc`(MM 读原始样本,非默认)时统计读数只有时域的 0.01–0.57×,同样警告。`cairn/DSP发端与PR.md` §44。)
- **预编码与 Viterbi**:a = 1 + 预编码时 Viterbi 的一个错误解码后变两个,BER 比不预编码略高;预编码的价值在给 LMS / CDR
  的逐符号判决不传播。

示例 `examples/36_pr_rx_alpha.py`:a ∈ {0, 0.25, 0.5, 0.75, 1} × 三个损耗,以及 reach 扫描(对照 a = 0 + Viterbi)。
`examples/38_pr_three_cursor.py`:delta / 1 + aD / 1 + aD + bD² / + cD³ 的 reach 阶梯。第三个受控光标在示例的种子上比两个多约 0.5 dB
(+0.52 dB;种子 7 / 8 / 9 +0.27 / +0.28 / +0.25,四个种子平均 +0.33 dB,三个不到事先定的 0.5 dB 门槛;
同 256 状态,memory 2 的 1024 状态不再多)—— 可以用,不推荐。

**发端 PR(`at: tx`)**:`TxPipeline.pr_filter` 在电平之后、FFE 与 DAC 之前做 (x_k + a·x_{k−1}) / (1 + a)。除以 1 + a 让合成信号的
峰值等于不整形时的峰值 —— DAC 与驱动器的满量程不变,多出来的电平从电平间距里出。收端用同一个 1 + aD 目标检测
(FFE 起始解、LMS、Viterbi 光标与收端 PR 相同);收端的主光标在不含 PR 的脉冲上定位(a = 1 时整形脉冲有两个等高光标)。

线性链路、噪声在收端时,发端整形不改变收端 FFE 要反演的东西(信道,一直到 delta),所以拿不到收端 PR 省下的噪声放大;
峰值受限时还要再付最多 20·log10(1 + a)。示例 `examples/37_pr_tx_vs_rx.py` 三方同台(无 PR / 收端 / 发端):发端 PR 的 reach ≈ 无 PR − 20·log10(1 + a),收端 PR 多 5.0 dB。

**光 duobinary(发端带宽受限)**:调制器自身的低通就是 1 + D 滤波器,发端只需预编码 —— 在这里就是收端 PR(a ≈ 1,可配预编码),
不是 `at: tx`。示例 `examples/40_pr_optical_duobinary.py`(VCSEL 的 f_r 当带宽限制):噪声在调制器后(RIN、PD / TIA)时收端 PR
让需要的 f_r 从 14.24 降到 11.88 GHz,发端 PR 要 16.69–17.15 GHz;噪声在发端(`tx.noise_rms`,调制器带宽之前)时带宽限制几乎
不扣分,PR 都不赚(固定 a = 1 的收端 −1.3…−2.2 dB,MMSE 选 a 时选回 delta、持平,发端 −3.0…−5.5 dB 噪声容限)。发端该做的是预加重(host Tx FFE),不是整形。

---

## 19. TI-ADC 校准(后台 / 前台)

`adc.offset_sigma` / `gain_sigma` / `skew_sigma_ui` 给每个 lane 抽失配。`adc.calibrated: true` 是**理想模型**(失配抽了再置零,
等于"校准完美");`adc.cal` 是**真实算法**,只对 `rx.arch: adc_dsp` 生效,两者互斥:

```yaml
rx:
  adc:
    offset_sigma: 0.01
    gain_sigma: 0.03
    cal:
      mode: background     # off(默认,逐位等于不设)| background | foreground
      mu_offset: 0.0009765625   # 2^-10,按该 lane 的每次转换计
      mu_gain: 0.0009765625
      mu_skew: 0.00390625       # 2^-8;0(默认)= 不校 skew
```

- **算法**(`cdr/adc_kernel.py`,量化器之后、数字域):每次转换先用当前估计修正 `(q − ô_l)·ĝ_l`,再更新 ——
  offset 估计是该 lane 的滑动均值(数据零均值),功率估计是 `(q − ô_l)²` 的滑动均值,增益 `ĝ_l = sqrt(各 lane 平均功率 / 本 lane 功率)`
  (只把 lane 拉齐,整体增益交给 FFE)。功率从 0 起、各 lane 一起涨,比值一开始就对;但前几个样本太少,
  增益在每个 lane 满 `1/mu_gain` 次转换之前保持 1。
- **步长的取舍**:时间常数 `n_lanes / mu` 个符号(16 lane、2⁻¹⁰ 时 1.6 万);残差是估计从数据本身方差里带走的那份,
  offset 约 `sqrt(mu/2)` × 信号 rms。示例 `examples/39_adc_calibration.py`(112 GBd PAM4、offset 10 mV、gain 3 %、10⁶ 符号、只打分末 1/4):

  | 步长 | 时间常数 [符号] | 稳态 SNR | offset 残差 | gain 残差 |
  |---|---|---|---|---|
  | 未校准 | — | 16.56 dB | 8.89 mV | 3.21 % |
  | 2⁻⁸ | 4 096 | 23.60 dB | 3.95 mV | 2.11 % |
  | 2⁻¹⁰ | 16 384 | 26.31 dB | 1.82 mV | 1.01 % |
  | 2⁻¹² | 65 536 | 27.44 dB | 0.57 mV | 0.33 % |
  | 2⁻¹⁴ | 262 144 | 27.52 dB | 0.20 mV | 0.09 % |
  | 理想(`calibrated`) | — | 27.65 dB | 0 | 0 |

  (2026-10-30 冲激按 ISI 尾巴截断后重跑;此前各行 SNR 15.04 / 23.38 / 26.28 / 27.59 / 27.66 / 27.82 dB。
  2026-11-05 失配改从独立流抽(`per_link_rng`,同一种子在任何码元数下是同一颗芯片),抽到的是另一颗:此前 14.94 dB / 10.25 mV / 2.86 %,
  各步长行 23.61 / 26.33 / 27.47 / 27.52 dB,校准后的读数在 0.03 dB 内。)

- **打分要避开收敛段**:`sim.cdr_settle + train_symbols` 不管校准;小步长时把 `sim.warmup_discard` 设到几个时间常数以上,
  否则 BER / SNR 里混着收敛过程。
- **skew(`mu_skew` > 0)**:每个 lane 用自己的 Mueller-Muller 鉴相器(修正后的 ADC 字,围绕该 lane 的样本,按外层电平归一)
  调本 lane 的采样延时 `cal[4]`;各 lane 的修正量保持零均值 —— 公共相位是 CDR 的,两个积分器管同一个相位会互相漂。
  能测到的只是各 lane 相对 skew(去掉均值)。112 GBd、0.05 UI(抽到 0.041)rms skew、4×10⁵ 符号:2⁻⁸ 时残差 0.008 UI、与真值相关 0.98,
  SNR 回到无失配的 0.1 dB 内;2⁻⁷ 起残差变大(0.014 UI),2⁻¹¹ 太慢(4×10⁵ 符号内只走了一半)。
  鉴相器用的是符号判决(sign),offset 失配很大而又不校 offset 时它收敛得差(实测残差 0.02 UI vs 0.009),所以三个环一起开。
- **三种失配同时**(示例 39 第二部分,skew 0.04 UI,10⁶ 符号):未校准 16.22 dB;只开 offset + gain 25.04 dB(skew 留着,
  上限是同一链路上理想 offset / gain 模型的 25.17 dB);三个都开 27.35 dB,skew 0.041 → 0.008 UI rms(2026-11-05 失配改独立流前 14.73 / 25.03 / 25.13 / 27.36 dB、0.042 → 0.007;2026-10-30 冲激按 ISI 尾巴截断前 14.81 / 25.09 / 25.23 / 27.46 dB、残差 0.010 UI)。
- **对比要在同一链路实例上**:`calibrated: true` 抽了失配再置零,之后的 skew、ENOB 噪声、Rx 时钟与未校准完全相同。
  (2026-10-07 前它跳过这次抽取,理想模型于是是另一组 skew —— 曾被误读成"有 skew 时 offset / gain 环收敛变慢",见 CHANGELOG。)
  但 `offset_sigma: 0` 与 `offset_sigma: 0.01` + `calibrated` 不是同一实例(前者不抽),只能和同 sigma 的运行比。
- `res.extras["adc_cal"]`:运行结束时的状态,行 = [offset, 功率, 增益, 已转换次数, 延时修正(样本)],列 = lane;
  与 `extras["adc"]` 里抽到的真值对照即残差。
- **定点 / RTL**(`numeric.mode: fixed`):offset / gain 校准在 ADC 字与 FFE 之间做成整数(`dsp/fixed_loop._cal_word_py`,
  `rtl/adc_dsp_loop.sv` 同一份语义,lockstep 第四段)。offset 是浮点那份的整数版(`o += rnd(d, sh_o)`);gain 是**硬件形式** ——
  不开方、不除法,LMS 把本 lane 修正后的功率拉向各 lane 的滑动平均功率(`g += rnd(pm − y², sh_g)`),平衡点与浮点相同,
  动态不逐位等同。寄存器:`numeric.cal_frac_bits`(offset 与平均功率的小数位,默认 16)、`cal_gain_bits`(增益小数位,默认 14);
  步长取最近的 2 的幂;gain 步长按浮点跑出的 ADC 输出功率换算(LMS 的步长要有功率的尺度)。
  实测(112 GBd、offset 10 mV + gain 3%、2×10⁵ 符号、末 1/4):2⁻⁸ / 2⁻¹⁰ / 2⁻¹² 下浮点 23.61 / 26.06 / 26.29 dB,
  定点 23.49 / 25.88 / 26.07 dB。(这一条和下面两张分辨率表、skew 定点的数是 2026-10-07 量的,那时 ADC 的 DFE 还没起作用
  —— ROADMAP P1 #21;示例 39 的数之后高 0.6–0.9 dB,这些没有重量。)
- **公共增益钉住**:gain LMS 只把各 lane 拉齐,各 lane 一起乘同一个数对它不可见 —— 寄存器的舍入噪声在这个方向上随机游走。
  所以生效增益 = 寄存器 − 各 lane 平均 + 1(另记一个和寄存器,lane 数是 2 的幂时平均是移位),公共方向精确为 1;SV 同一份。
  (2026-10-07 前没钉:默认 14 位看不出,9–10 位时公共增益漂到 0.7–0.85,见 CHANGELOG。)
- **校准字的分辨率**(同上条件、2⁻¹⁰、2×10⁵ 符号末 1/4,定点):

  | `cal_gain_bits` | 4 | 6 | 8 | 9 | 10 | 12 | 14(默认) |
  |---|---|---|---|---|---|---|---|
  | SNR [dB] | 24.05 | 24.05 | 25.26 | 25.89 | 25.93 | 25.85 | 25.88 |

  | `cal_frac_bits` | 1 | 2 | 4 | 8 | 16(默认) |
  |---|---|---|---|---|---|
  | SNR [dB] | 12.93 | 25.87 | 25.81 | 25.88 | 25.88 |

  gain 字 ≤ 6 位时步长在一个 LSB 以下(`rnd(·, sh_g)` 总是 0),等于只校 offset(24.05);8 位差 0.6 dB,≥ 9 位饱和。
  offset 只有 1 位小数(半个 ADC LSB)时修正本身的量化把中点推过判决门限,比不校还差;≥ 2 位饱和。0.1 dB 内的起伏是噪声。
- **定点 / RTL 的 skew 修正**:每 lane 一个整数修正寄存器(相位寄存器单位,2^-ph_frac UI),由该 lane 在校准后的字上的 MM 鉴相器驱动,
  步长取最近的 2 的幂移位;生效值是寄存器减各 lane 平均(lane 数是 2 的幂,求平均是移位,零均值精确到 LSB),从相位寄存器里减去后取 PI 码 ——
  修正分辨率因此是一个 PI 码(2^-pi_bits UI)。三种失配(skew 0.04 UI)、offset / gain 2⁻¹⁰、2×10⁵ 符号末 1/4:
  `mu_skew` 2⁻⁷ / 2⁻⁸ / 2⁻⁹ 下浮点 25.80 / 25.95 / 25.93 dB,定点 25.42 / 25.75 / 25.79 dB,定点 skew 残差 0.019 / 0.009 / 0.005 UI;
  只开 offset / gain 的定点 24.77 dB(公共增益钉住后重测)。SV 同一份语义,lockstep 的校准段比对末态修正寄存器。
- **前台校准(`mode: foreground`)**:上电时每个 lane 测一次 —— 输入短接测 offset,±`fg_ref`·FS/2 的已知参考测增益
  (`fg_samples` 次转换取平均,默认 4096 次、0.8),经该 lane 自己的量化器和 ENOB 噪声;之后修正冻结、不再跟踪。
  修正 `(x − ô)/ĝ` 折进量化器之前的 offset / gain(`extras["adc"].offsets` / `gains` 是残差,`true_offsets` / `true_gains` 是抽到的值,
  `fg` 是测到的估计)—— 这是近似:真实电路在量化后数字修正,量化台阶不跟着缩放。测量用单独的随机流(`[sim.seed, 0xCA1]`),
  链路实例与 `off` / `background` / `calibrated` 完全相同。不校 skew;定点模式下数字校准关闭(修正已在模拟侧)。
  示例 39 第三部分(10⁶ 符号末 1/4,无 skew):

  | | ENOB 6.5 | 无 ENOB 噪声(只量化) |
  |---|---|---|
  | 理想(`calibrated`) | 27.65 dB | 30.38 dB |
  | 后台 2⁻¹² | 27.44 dB | 30.03 dB |
  | 前台 64 次 | 27.60 dB(0.28 mV / 0.079 %) | 29.71 dB(0.71 mV / 0.184 %) |
  | 前台 1024 次 | 27.65 dB(0.07 mV / 0.016 %) | 同上 |
  | 前台 16384 次 | 27.65 dB(0.01 mV / 0.006 %) | 同上 |

  (2026-10-30 冲激按 ISI 尾巴截断后重跑;此前 27.82 / 27.59 / 27.76 / 27.81 / 27.81 与 30.68 / 30.25 / 30.08 dB。;2026-11-05 失配改独立流前后台 27.47 / 30.06 dB、前台 64 次 0.27 mV / 0.072 %、无噪声 29.83 dB(0.70 mV / 0.173 %)。)

  括号里是 offset / gain 残差 rms。有噪声时噪声给量化器加了抖动,平均次数越多越准(残差 ∝ 1/√M);
  没有噪声时常数输入每次转换都得同一个码,再多次也只是同一个数 —— 残差停在量化误差 q/√12(这里 0.68 mV),
  反而不如后台(数据本身在量化器上是"抖动"的)。前台测量要越过 q/√12,需要抖动(噪声或注入)。
- 统计引擎本来就不建 lane 失配,校准对它无影响。
  (2026-11-03:失配每条链路只抽一次,一次时域运行不代表这条"设计":`PAM4 224G ADC (TI mismatch)` 预设 8 个种子的 BER 从 0 错到 1e-2,
  合起来 2.0e-3;统计引擎给的是对抽取的平均(1.25e-3)。对照时用多个种子合起来数:
  `halo_serdes.analysis.seed_spread(cfg, range(1, 9), n_symbols=...)` 返回每个种子的 BER、合起来的 `pooled_ber`、`median_ber` 与统计读数;
  GUI / 手机研究页 "Draw spread" 就是它(8 个种子 × 至多 4 万码元)。)
  (更正 2026-11-05:上面 8 个种子的数是旧抽法下的 —— lane 失配与比较器失调当时接在按码元数抽的噪声后面,同一个种子换码元数就换了芯片。
  现在每链路的抽取用 `[sim.seed, tag]` 的独立流(`engine.timedomain.per_link_rng`),种子在任何码元数下是同一颗芯片。
  重量:128 个种子 × 4 万码元合起来 9.4e-4、统计 1.25e-3(1.34×),34 个种子 0 错、最大 1.3e-2;8 个种子的池子落在 128 个的 0.19–2.0×,
  所以 Draw spread 页看散布,和统计引擎对照要几十个种子。)
  (更正 2026-11-03:统计引擎现在把 `cal.mode: off` 下的 lane offset / gain / skew 失配当作对抽取求系综的白噪声加进 ADC 噪声(`stat_noise.ti_mismatch_sigma`);`calibrated: true` 归零 offset / gain,后台环路 `mu_skew` > 0 时 skew 也去掉;后台 / 前台校准的残差不建 —— 对它们统计引擎按"校准干净"算。)

## 20. 功耗估计(pJ/bit)

`analysis/power.py` 按模块给一条链路方向的功耗,只读配置、不跑仿真。**系数全是公开数据的估计**(出处、区间与推导见
`cairn/功耗建模.md`),所以读**比值**:两种收端、ADC 分辨率、PR 目标长度、LPO / CPO / retimed 之间谁贵多少,不是绝对预算。

```python
from halo_serdes.analysis.power import PowerCoefficients, power_report, trellis_states

r = power_report(cfg)                    # 默认系数
print(r.table())                         # 逐块 mW 与 pJ/b
r.pj("host.rx")                          # 收端合计 pJ/b;"host.rx.adc" / "host.rx.mlsd" / "optics" / "retimer" 同理
trellis_states(cfg)                      # Viterbi 状态数 = N^(len(pr.target) - 1 + mlsd.memory)

import dataclasses                       # 换系数做敏感度:FOM、Schreier 定律、数字开销……
k = dataclasses.replace(PowerCoefficients(), adc_fom="schreier", digital_overhead=3.0)
power_report(cfg, k).pj_per_bit
```

- **算什么**:发端每 bit 一个总量(有 `tx.dac_bits` 时加数字 FIR);两种收端共用的前端 / 时钟 / CDR 用同一个系数(比较时抵消);
  混合信号的比较器(数据 N − 1,tap1 展开 × N,加误差、边沿比较器)与模拟 DFE 抽头;ADC 按 Walden(每 bit ×2)或 Schreier(×4)
  定律,`adc.enob` 未设时按 `n_bits` 计价(理想量化器的功耗没有意义,备注里会写);数字 FFE / DFE / Viterbi 按运算次数 ×
  Horowitz 45 nm 能耗 × DeepScaleTool 的 45 → 7 nm 缩放;有光路加一个光路总量(`topology.optics_placement`:`pluggable` 按可插拔模块
  9.0、`co_packaged` 按共封装光引擎 6.9 pJ/b),`retimer: both` 加两对收发。
- **不算什么**:数字块只算运算(寄存器、时钟树、并行展开、LMS、幸存路径存储不算,是下限);每 bit 能耗与符号率无关(假设);
  发端驱动随走线、摆幅的变化(`tx_j_per_bit` 是常数:CPO 的主机走线短,模型只从收端配置看得到它省下的那部分);外置激光源单列与否,
  资料没说。(2026-10-12 前这里写"CPO 与 LPO 在模型里同价",现已区分。)
- **示例** `examples/41_power_budget.py`:与已发表总量核对(112 Gb/s 收发器 4.23 vs 4.63 pJ/b,retimed 减 LPO 8.51 vs 实测 7.4–8.5),
  示例 07 的两种收端(混合信号 1.60、ADC 4.81 pJ/b),224G LR 杠杆(Viterbi 每多一个受控光标 ×3.76 / ×3.91),
  示例 33 的三种拓扑(同收端下 CPO 比 LPO 少 2.10 pJ/b;再用时域阶梯找 100 m 处各自要的 ADC —— LPO ENOB 5.0、CPO 3.5 ——
  按各自收端计价 LPO 12.57、CPO 9.74 pJ/b),以及每个结论在系数区间两端是否还成立。

---

## 21. 共享时钟的 lane 间 skew 预算

一个 CDR 的时钟采 N 条 lane 时(一条 lane 的环路带全部,或一个环路听所有 lane),数据晚到 s UI 的 lane 被早采 s UI。
`analysis/skew.py` 给静态部分:lane 偏离自己锁定点时的 BER 曲线,它的 DFE、判决电平(ADC 还有 FFE)在那个相位上重新适应。

```python
from halo_serdes.analysis import lane_curve, shared_cdr
from halo_serdes.engine.cascade import initial_ffe_taps

c = lane_curve(cfg, n_phases=32)          # 每个偏移一次统计引擎(run_statistical(phase_ui=d))
c.at(-0.1)                                # 偏离锁定点 -0.1 UI 的 BER(对数线性插值,过半 UI 回绕)
c.best_offset_ui                          # 曲线最低点(bang-bang 环路常锁在它之后 0.1-0.2 UI)
c.window(2.19e-4), c.budget_ui(2.19e-4)   # BER <= 目标的偏移区间与宽度 = 可放进去的 lane 间 skew 总跨度

r = shared_cdr(c, [0.0, 0.06, -0.09, 0.13], policy="minmax")   # 或 "master"(master=i)、"average"
r.phase_ui, r.offsets_ui, r.ber, r.worst, r.mean

# ADC 收端要给 lane 在每个偏移处适应到的 FFE:一组,或"采样相位(UI,距脉冲峰值)-> FFE"
c_adc = lane_curve(cfg_adc, ch, ffe_taps=lambda at: initial_ffe_taps(cfg_adc, ch, at_ui=at))
```

- 不是"读一次运行的浴盆":ADC 的浴盆沿用锁定点的 FFE(示例 45:−1/4 / +1/4 UI 读高 80.1× / 81.5×(2026-10-31 DFE 误码链加 p3 之前 86.1× / 93.8×;2026-10-30 冲激按 ISI 尾巴截断前 110.9× / 100.3×;2026-10-27 DFE 误码传播计入 FFE 着色之前 101.6× / 78.8×);对时域 lane 自己收敛的 FFE
  偏 1/4 UI 读高 21× 是 P1 #21 之前量的),均衡后脉冲的最大样本也可能不是主光标。
  离开锁定点读统计结果用 `run_statistical(phase_ui=d)`。
- 对时域(冻结环路停在偏移处、叠上一段自由运行环路的游走,均衡器从那里的游标起步):混合信号 NRZ 28G 0.67–1.09×、PAM4 32G 0.71–0.99×
  (PAM4 猎振 σ 改正之前 1.05–1.73×,判决门限在模糊下保持之前 0.74–1.04×,ROADMAP P2 #29 / #30)(2026-10-15 前统计引擎在
  白时钟上不计 bang-bang 环路的游走、时域 lane 静止,0.49–1.78×,ROADMAP P2 #27;P2 #27 当天、曲线在样本之间也算之前 0.92–1.31×,P2 #28);ADC 给定时域 lane 在该偏移收敛的 FFE 时
  0.93–1.47×(224G,1.5 mV,−1/4…+1/4 UI),用上面的 MMSE 起点代用 0.9–1.5× —— 代用解就是时域引擎自己的起点
  (`timedomain.adc_start`),LMS 几乎不离开它。2026-10-14 前代用解是一份漏了发端 FFE 的拷贝,14–25×(ROADMAP P2 #23)。
- 曲线是在"别的 lane 的时钟上"读的(`run_statistical(own_clock=False)`):NRZ 带 DFE 时,推晚环路的数据就是它接着错的数据(码型-相位因子),
  这份相关只有驱动时钟的那条 lane 有;`c.own_ber` 是这条 lane 用自己环路时锁定点的 BER,`shared_cdr("master")` 给主 lane 用它。
  一个环路听全部 lane 时(`"average"`)猎振按 1/√N 变小,曲线要按 lane 数取:`lane_curve(cfg, voters=4)`(不符时 `shared_cdr` 告警;
  NRZ 16G 15 mV 八条 lane 读单 lane 自己环路的 0.094×)。不含:各 lane 的串扰相位随 skew 变
  (要的话每条 lane 自己建 `cfg.crosstalk`,`shared_cdr` 收一组曲线)。
- 多条 lane 在一个时钟上一起跑的时域(混合信号与 ADC):

  ```python
  from halo_serdes.engine.shared_clock import run_shared_clock

  r = run_shared_clock(cfg, [0.0, 0.25, -0.125], policy="master")   # 或 "average";master=i
  r.ber, r.n_errors, r.lanes[i].extras["phase_track"], r.displacement
  run_shared_clock(cfg, [0.0] * 4, shared_tx_clock=True)          # 发端也共用一个时钟(DCD 仍各自的)
  ```

  每条 lane 默认独立码元(PRBS 不随种子变,多条 lane 用它就完全相关)。lane i 跑在 `sim.seed + i` 上 —— 一次运行里各 lane 的噪声与
  每链路抽取(ADC 失配等)互相独立,但**扫连续种子时会撞**:种子 s 的 lane 1 与种子 s + 1 的 lane 0 是同一颗芯片、同一串噪声(码元不同)。
  多种子扫共享时钟时,种子间隔取 ≥ lane 数(2026-11-05 审计)。
  NRZ 16G 15 mV 八条 lane:主 lane 1.53e-5、从 lane 7.44e-6
  (统计 0.90 / 1.13×),平均环路 9.6e-7(统计 1.33×)。ADC(224G,2.5 mV):从 lane 在偏移处对统计(FFE 在那里重解)0.83–1.09×(2026-10-31 冲激截断与误码链加 p3 之后重跑;此前 0.74–0.95×,2026-10-27 DFE 误码传播计入 FFE 着色之前 0.90–1.02×);
  PAM4 ADC 的 MM 读均衡后的样本,平均环路看不见 lane 的偏移、时钟停在起点而不是 skew 均值 —— `lane_curve` 给的曲线带着
  `pd_sees_offset`,`shared_cdr("average")` 按它放时钟(都看不见时放在 lane `master` 的锁定点)。一个时钟上的 lane 会一起出错
  (NRZ 16G 四条 lane:共享 CDR 7×、再共用发端时钟 17× 于独立时),每条 lane 的 BER 对得上,FEC 不能按独立 lane 读:
  `bit_errors` 每条 lane 的误码交给 `burst_profile_lanes`(4:1 比特复用下门限 0.14× / 0.003×,符号对四码字 0.93 / 0.87;PAM4 链路上弱得多 ——
  224G ADC 对各自独立的 lane 不动,PAM4 32G 低 5–8 %)。`cairn/多lane建模.md` §9。
- 示例 `examples/45_shared_cdr_skew.py`:三条链路的曲线、窗口、四条 lane 三种时钟放法;PAM4 32G 混合信号的 minmax 时钟
  下最差 lane 是单条 lane 用自己环路时的 2.14、KP4 门限下窗口 0.358 UI(2026-10-31 bang-bang 增益与鉴相噪声按边沿样本建之后,ROADMAP P2 #38;此前 2.35 / 0.351 UI,2026-10-21 bang-bang 相位按平稳分布平滑之后,ROADMAP P2 #32;此前 1.83 / 0.363 UI,PAM4 猎振 σ 改正之后,ROADMAP P2 #30;P2 #29 判决门限保持后
  一度 2.94 / 0.321 UI,那时 σ 读高、早侧偏悲观。此前 1.73 / 0.360 UI;2026-10-15 前 0.17 —— 那是静止采样的曲线,锁定点不在浴盆底;计入环路游走、DFE
  保持后浴盆底抹平,KP4 门限下窗口 0.514 → 0.360 UI;P2 #27 当天读 1.92 / 0.349 UI,样本之间线性插值读高,P2 #28);ADC 那条 FFE 跟着重解时 KP4 门限下窗口 0.424 UI
  (2026-10-31 DFE 误码链加 p3 之前 0.441 UI;2026-10-30 冲激按 ISI 尾巴截断前 0.459 UI;2026-10-27 DFE 误码传播计入 FFE 着色之前 0.435 UI),沿用锁定点的 FFE 只有 0.146 UI(加 p3 前 0.150,截断前 0.156)。
  `cairn/多lane建模.md` §8。
