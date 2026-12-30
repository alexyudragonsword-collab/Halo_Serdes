# Halo_Serdes

系统行为级高速 SerDes 仿真框架:NRZ(≤32 Gb/s)与 PAM4(≤224 Gb/s,106.25/112 GBd),
支持传统 mixed-signal 与 ADC-based 两种接收机架构的建模与对比。

设计蓝本来自对三个开源项目的深度调研(见 `docs/serdes_opensource_repos_analysis.md`):
serdespy(算法骨架)、PyBERT(S 参数/抖动/行为模型工程实践)、Stanford DragonPHY2
(ADC-DSP 架构硬件真值与验证方法学)。

## 安装

```bash
pip install -e .[jit,test]
```

## 快速开始

```bash
# 1) 跑一条完整链路(PAM4 224G,ADC-based 接收机)
python examples/01_nrz32_minimal.py                 # NRZ 最小链路
python examples/05_adc_rx_pam4_224g.py              # ADC-DSP 架构 + 逐 lane 诊断

# 2) 信道分析(Bode / 冲激 / 脉冲响应 + ISI 光标)
python examples/00_channel.py                       # 802.3ck Whisper 背板 (DC-40 GHz)
python examples/00_channel.py path/to/channel.s4p   # 换成自己的 s4p

pytest -q                                           # 全部单元测试
```

三行 Python 即可跑通一条链路:

```python
from halo_serdes.config.loader import load_config
from halo_serdes.engine import run_time_link

cfg = load_config("configs/pam4_224g_adc.yaml")
print(run_time_link(cfg).summary())     # BER / SER / slicer SNR
```

完整用法(选引擎、扫参数、加串扰、接 AMI/COM、定点)见
[`docs/USAGE.md`](docs/USAGE.md)。

## 图形界面 GUI

一个专业的 Plotly Dash 工作台,把 47 个示例脚本的全部分析能力变成交互式操作
(单次链路、双引擎交叉校验、眼图/浴盆、CTLE、自适应/CDR 动态、ADC 逐 lane、抖动预算、
reach 扫描、FEC、串扰、AMI/COM、定点、对比),左侧按链路分段配置,右侧结论 / 诊断 / 研究 /
对比四个工作区,共 20 个视图。界面不新增任何仿真逻辑,只驱动现有引擎并渲染结果。
详见 [`docs/GUI.md`](docs/GUI.md);20 个视图的图文导览见 [`docs/GUI_tour.md`](docs/GUI_tour.md)。

```bash
pip install -e ".[gui,jit,fec]"
halo-serdes-gui                                     # 或 python -m halo_serdes_gui
# 浏览器打开 http://127.0.0.1:8050/
```

## 能力总览

| 层 | 模块 | 能力 |
|---|---|---|
| 配置 | `config/` | YAML → frozen dataclass 参数单源;严格键校验、dotted-path 覆盖、字段级合法性校验 |
| 信号 | `core/` | `Waveform`/`SymbolStream`/`ResponseSet`(h/s/p/H 四响应);PRBS7-31、PRBS13Q/31Q、PRQS10 + 自同步检错;定点 QFormat |
| 信道 | `channel/` | Touchstone(1/2/4 端口,及 4 的倍数端口按每 lane 四个端口取;2026-11-03 前只收到 12)导入、混模转换、保守外推、广义端接、解析 RLGC;FEXT/NEXT 串扰与多 lane 侵略者组 + ICN;串扰环境进 `LinkConfig.crosstalk`(同步 lane 的 skew、准同步 lane 的 ppm,`examples/44`) |
| 发端 | `tx/` | 一条 `TxPipeline`(电平 → [PR 整形] → FFE → DAC → [发端噪声] → ZOH + 时钟边沿 → 驱动器压缩 → 驱动器带宽,七个引擎/分析入口共用);**DSP TX**:N bit DAC(温度计 + 二进制分段、单元失配 INL、削峰计数)、发端噪声 `tx.noise_rms`(在调制器带宽之前,`examples/40`)、驱动器压缩(与 E/O 同一个压缩系数 c,另有 tanh / 三次)、TX SNDR 与 R_LM(`analysis/tx_metrics.py`,`examples/35`);FIR 预加重、RJ/SJ/DCD 抖动注入(Farrow 边沿);**PLL 相噪剖面时钟**(`tx.clock.kind: profile`,从 pll_simulator 导出的 L(f)+杂散合成有色逐沿抖动;接收端采样时钟同样可挂剖面 `rx.clock`,CDR 追踪两者之差,统计引擎用 `cdr/linear.py` 的环路模型给出残余;见 [`docs/clock_profile.md`](docs/clock_profile.md)) |
| 前端 | `afe/` | CTLE、VGA、求和节点有限带宽;时间交织 ADC(offset/gain/skew 失配、ENOB) |
| 均衡 | `dsp/` | ZF/MMSE FFE、自适应 DFE(LMS/sign-sign)、Viterbi MLSE(可降状态:DFSE,`rx.mlsd.state_memory`,`examples/42`)与 sliding-detector MLSD、定点数据通路 |
| 时钟 | `cdr/` | bang-bang 与 Mueller-Müller CDR(二阶环、环路延迟、相位钳位) |
| 光互联 | `optical/` + `LinkConfig.topology` | **LPO / CPO / retimed,阶段 1–3**:电段 A → E/O(VCSEL 二阶 / EML 单极点)→ 光纤(OM4 模式带宽 / SMF 色散+啁啾)→ O/E(PD+TIA)→ 电段 B 作为级联 H(f) 进信道;散粒 + RIN + TIA 噪声随每个 PAM4 电平的光功率变化,两个引擎共用一个噪声对象(`examples/32`);重定时串联(`engine/cascade.py`,`examples/33`);L-I / EAM 大信号曲线与 802.3 TDECQ(`analysis/tdecq.py`,`examples/34`) |
| 引擎 | `engine/` | 时域 MC、StatEye 统计(PDF 卷积外推 1e-15)、静态快评、Tx-FIR 背channel 训练 |
| 分析 | `analysis/` | 眼图/浴盆、三层抖动分解、JTOL、IEEE 802.3 COM(93A/178A)、波形重建;**按模块的功耗估计**(`analysis/power.py`:ADC 按 Walden / Schreier FOM、FFE / DFE / Viterbi 按运算次数、比较器、光路(可插拔模块 / 共封装光引擎)与重定时器,pJ/bit;系数是公开数据的估计,读比值,`examples/41`);**共享时钟的 lane 间 skew 预算**(`analysis/skew.py`:lane 偏离锁定点、均衡器在那里重新适应后的 BER 曲线,窗口与三种时钟放法,`examples/45`);多条 lane 共一个时钟的时域运行(`engine/shared_clock.py`:主 lane 带 / 平均环路,混合信号与 ADC 两种接收机) |
| 编码 | `fec/` | RS-KP4/KR4 + pre/post-FEC 换算、级联内码模型;误码位置按 lane 复用与码字交织映射到 RS 符号、成串误码的帧错误率,一组 lane 的误码合起来分事件(一个时钟上的 lane 一起出错时,`burst_profile_lanes`)(`fec/interleave.py`,`examples/43`) |
| 接口 | `io/` | IBIS-AMI(真实 C ABI 执行编译模型 / pyibisami 厂商模型)、COM 适配器 |
| 界面 | `halo_serdes_gui/` | Plotly Dash 工作台(链路分段配置 + 四工作区 20 视图)+ Windows 桌面打包 |
| 硬件 | `rtl/` | FFE+DFE+slicer、带 CDR 的数字后端、sliding / Viterbi / 降状态(DFSE)MLSD 的 SystemVerilog 独立实现,与 Python 黄金模型 bit-exact lockstep |

**规模**(2026-12-27):核心库 ~21.8k 行 / 应用层与 GUI ~6.4k 行 / 测试 ~19.7k 行 / 示例 ~7.1k 行;
**1536 项测试**(1535 通过、1 项跳过,本地全量 2026-12-30,feat/p45-preset-deep-walkthrough,装了 iverilog、旁边有 pll_simulator 检出;没有它时 vendor 检查的 2 项跳过,是 1533 / 3;闭式解、黄金数据、数值等价、双引擎交叉校验、RTL lockstep)、
**47 个编号示例**(`examples/00`–`46`)。(2026-11-02 时为 20.2k / 6.2k / 18.5k / 7.1k 行;2026-10-03 时为 9.8k / 4.2k / 7.3k / 4.4k 行、1015 项测试。)

## 路线图

| 阶段 | 内容 | 状态 |
|---|---|---|
| 0 | 骨架 + 配置 + core + 信道层 | ✅ |
| 1 | NRZ 32G 最小链路(ZF/MMSE FFE + 理想 DFE + MC BER) | ✅ |
| 2 | 时域引擎 + mixed-signal 架构(自适应 DFE + BB-CDR + 抖动注入) | ✅ |
| 3 | StatEye 统计引擎 + 双引擎交叉校验(MC 比值 0.92×) | ✅ |
| 4 | ADC-based 架构(TI-ADC + 数字 DSP + MM-CDR) | ✅ |
| 5 | MLSD(Viterbi/滑动检测器)+ RS-FEC(KP4/KR4)+ 抖动分解 + 双架构对比 | ✅ |
| 6 | 定点双模式(bit-true)+ RTL 黄金模型出口(lockstep 向量) | ✅ |
| G | Plotly Dash GUI(四个工作区、20 个视图)+ Windows 桌面打包(PyInstaller / Nuitka) | ✅ |
| + | 抖动预算、IBIS-AMI/COM 接缝、时域 FEXT/NEXT 串扰 | ✅ |
| ++ | 忠实 IEEE 802.3 COM(93A/178A)、多 lane 串扰 + ICN、MLSD/1+D 预编码接入引擎、<br>IBIS-AMI 真实 C ABI 执行、JTOL、RTL bit-exact lockstep、CI(测试/lint/lockstep) | ✅ |

六个阶段之后又完成三项增量(抖动预算、IBIS-AMI/COM、时域串扰)、Plotly Dash GUI(当时 17 个标签页,现为四个工作区 20 个视图),
以及第二梯队:忠实 802.3 COM、多 lane 串扰 + MLSD/预编码接线、IBIS-AMI 真执行、
JTOL、RTL lockstep、Windows 打包。

关键达标指标:
- 统计引擎 vs 蒙特卡洛交叉校验比值 **0.92×**(要求 <2×;示例 04,2026-10-13 静态引擎的 FFE 改为 DFE 感知前 1.03×);
- 对外部独立实现 serdespy 1.0(`tools/external_check.py`):信道 |H| 一致到 0.06 dB;三条 Whisper 链路在整段冲激下 SER 为它的
  0.87–1.20×,而默认的冲激截断丢掉长尾 ISI,带 CTLE 的两条读 0.70–0.82×(偏乐观,待修,ROADMAP P1 #42);
- 10⁶ 符号 @106.25 GBd 时域全链路 **OSR16 8.1 s / OSR32 11.6 s**(要求 ≤2 min;
  本机实测,峰值内存约 0.9 GB;长跑开 `sim.stream`,10⁶ 符号 OSR32 峰值 0.33 GB、5×10⁶ 符号可跑);
- 双架构对比复现业界结论:mixed-signal 在 Nyquist 损耗 −10 到 −15 dB 之间崩溃(−14.8 dB 时 SER 2.6e-2),
  ADC/DSP 架构到 −25 dB 仍 0 误码(3×10⁵ 符号);
- 定点数据通路 ≥5 bit 权重与浮点判决一致(4 bit 时失配 6.7e-2),DragonPHY2 流片位宽(10b)
  为默认 Q 格式;`rtl/` 的 SystemVerilog 实现与黄金模型逐位一致(`bash rtl/run_lockstep.sh`)。

信道数据:`data/channels/` 内含 TEC Whisper 42.8"(802.3ck COM 参考,DC-40 GHz)与
IEEE 802.3 peters_01_0605 系列(≤15 GHz,适用于 ≤16G 速率)。

## 文档索引

| 文档 | 内容 |
|---|---|
| [`ROADMAP.md`](ROADMAP.md) | **待办**:尚未做的事,按可信度影响排序,每条附证据 |
| [`CHANGELOG.md`](CHANGELOG.md) | 更新日志:按里程碑组织的完整演进 |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | **贡献指南**:环境、推送前检查、CI 守什么、按改动类型的额外要求、记录与 PR 约定 |
| [`AGENTS.md`](AGENTS.md) | 协作规则与导航:六条铁律、阅读顺序(`CLAUDE.md` 是指向它的一行) |
| [`docs/TUTORIAL.md`](docs/TUTORIAL.md) | **上手教程**:从 Touchstone 到 KP4 裕量,GUI 一步步走一遍 + 等价脚本(十分钟) |
| [`docs/USAGE.md`](docs/USAGE.md) | **使用指南**:按任务组织(跑链路、扫参数、串扰、COM、AMI、定点、导出) |
| [`docs/clock_profile.md`](docs/clock_profile.md) | 时钟相噪剖面文件格式:pll_simulator 与本库之间唯一的接缝(f0、L(f)、杂散、单位约定、读取算法) |
| [`docs/GUI.md`](docs/GUI.md) | GUI 安装/启动/各标签页用法、桌面版打包 |
| [`docs/GUI_tour.md`](docs/GUI_tour.md) | GUI 图文导览(实拍截图) |
| [`docs/SUMMARY.md`](docs/SUMMARY.md) | 工程总结:三次架构探索与结论 |
| [`docs/COMPARISON.md`](docs/COMPARISON.md) | 与 serdespy / PyBERT / DragonPHY2 的能力对比 |
| [`docs/serdes_opensource_repos_analysis.md`](docs/serdes_opensource_repos_analysis.md) | 三个参考库的深度调研(设计蓝本) |
| [`rtl/README.md`](rtl/README.md) | 黄金模型 → RTL 的 bit-exact lockstep |
| [`android/README.md`](android/README.md) | Android(Chaquopy)M0 可行性验证工程与 CI |
| [`packaging/README.md`](packaging/README.md) | Windows 桌面 exe 打包(PyInstaller / Nuitka) |

## 架构包络约定

**产品级 mixed-signal 包络**(CTLE + DFE(tap-1 unrolled)+ BB-CDR、
无 RX FFE),三层结构,由 Whisper 参考背板上的极限扫描标定
(`examples/12`:第一次闭眼前最后一个开眼点 NRZ −29.0 dB、PAM4 −18.7 dB,相差 10.3 dB(扫描步长 1.6 dB),
与 PAM4 的电平代价 20·log10 3 ≈ 9.5 dB 相符;2026-10-17 加 PAM6 −16.1 dB、PAM8 −14.5 dB(1 GBd 步长),
对 PAM4 差 2.6 / 4.2 dB,电平代价 20·log10(5/3) = 4.4、20·log10(7/3) = 7.4 dB —— PAM8 最后一个开眼只剩 1.3 mV。
2026-10-30 起冲激按 ISI 尾巴截断(ROADMAP P1 #42),重新标定:NRZ 极限 30 → 28 Gb/s、PAM4 36 → 32 Gb/s、PAM4 舒适区 32 → 28 Gb/s,
PAM4 32G 预设因此落在极限上、跑时给 marginal 告警;PAM6 / PAM8 与其余层不变):

| 层级 | NRZ | PAM4 | PAM6 | PAM8 | 引擎行为 |
|---|---|---|---|---|---|
| 默认锚点 | 16 Gb/s(`LinkConfig()`,`nrz_16g_ms.yaml`) | 32 Gb/s(`pam4_32g_ms.yaml`;在极限上,marginal) | — | — | NRZ 静默 |
| 舒适区上限 | ≤ 24 Gb/s | ≤ 28 Gb/s(14 GBd) | ≤ 30 Gb/s(12 GBd) | ≤ 24 Gb/s(8 GBd) | 静默(参考信道上眼高 ≥ ~25% 电平间距) |
| 绝对极限 | ≤ 28 Gb/s | ≤ 32 Gb/s | ≤ 32.5 Gb/s(13 GBd) | ≤ 33 Gb/s(11 GBd) | **marginal 告警**(数 mV 眼,FEC 工况,逐信道验证) |
| 硬顶 | 30 GBd 符号率(不分调制) | 同左 | 同左 | 同左 | **exceeds 告警**(未建模的电路墙:CTLE 增益带宽/判决器孔径/时钟路径) |

超过绝对极限或硬顶 → `exceeds` 告警并建议 `rx.arch: adc_dsp`
(TI-ADC + 数字 FFE/DFE/MLSD + MM-CDR);纯信道可行性评估用
`run_static_link`(其 FFE 为链路总线性均衡预算,非 RX 电路)。

## 许可

MIT,见 [`LICENSE`](LICENSE)。参与贡献见 [`CONTRIBUTING.md`](CONTRIBUTING.md)。
