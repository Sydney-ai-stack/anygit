# Anygit

**Anygit — git anything.**

Anygit gives Git a semantic view of engineering files. `git diff` and `git merge` follow reference designators and fields (a resistor value, a footprint, a tolerance), and the bytes you commit stay in the format your tools already write.

Phase 1 implements two open text formats:

| Format | Extension | Adapter |
| --- | --- | --- |
| KiCad schematic | `.kicad_sch` | `kicad_sch` |
| LTspice | `.asc` | `ltspice` |

The [roadmap](docs/DESIGN.md#roadmap) names later formats. Phase 1 implements the two in the table.

## Quickstart

Python 3.11 or newer.

```bash
pip install anygit
cd your-repo
anygit init
```

Then use Git as you already do:

```bash
git diff
git merge
```

`anygit init` scans the working tree (it skips `.git`) for known files, writes `.gitattributes`, and sets repository-local Git config with `git config --local`. If the directory is not a Git repository yet, `init` runs `git init` first. Running `init` again updates the same attributes and config.

A KiCad or LTspice value edit then shows up as a semantic line:

```text
R12 value 10k -> 4.7k
```

LTspice wiring applies when an `.asc` file starts with `Version 4` or contains `SYMATTR`.

## What stays in your hands

- Git remains the interface: the `git` CLI, GitHub, GitLab, and VS Code.
- Phase 1 stores the tool's own file bytes. `init` does not install a clean or smudge filter. textconv is read-only and is used for display.
- Anygit reads your files, and it writes a file when Git invokes the merge driver. It does not modify KiCad, LTspice, or any other application, and it does not need a vendor plugin or vendor permission.

## Commands

```text
anygit init [PATH]
anygit textconv FILE
anygit diff FILE_A FILE_B
anygit merge-driver --format FORMAT ANCESTOR CURRENT OTHER PATHNAME
anygit adapters
anygit new-adapter NAME
anygit test-adapter NAME
```

`anygit diff` exits 0 when nothing changed, 1 when there are semantic changes, and 2 on a usage or parse error. `anygit merge-driver` writes the merged file to `CURRENT`. It exits 0 on a clean merge and 1 when it reports conflicts. Conflicted fields keep the `ours` side in the file. `anygit new-adapter` writes a skeleton, a test, and fixtures. `anygit test-adapter` runs conformance and exits non-zero on failure.

Details, the adapter tiers, and the roadmap are in [docs/DESIGN.md](docs/DESIGN.md). Adding a format is described in [CONTRIBUTING.md](CONTRIBUTING.md).

## Legal

Binding project rules are in [LEGAL.md](LEGAL.md). That page is not legal advice.

Product names are descriptive only, as in "supports KiCad files". Anygit does not ship vendor logos. Anygit is not affiliated with, endorsed by, or sponsored by the owners of KiCad, LTspice, or any other product named in this repository.

## License

Apache License 2.0. See [LICENSE](LICENSE).

## 中文

**Anygit — git anything.**

**Anygit — 给任何文件用上 git。**

Anygit 让 Git 按工程语义理解文件。`git diff` 和 `git merge` 跟着参考标号和字段走（阻值、封装、容差），提交进仓库的字节仍是你的工具原本写出的格式。

第一阶段实现两种开放文本格式：

| 格式 | 扩展名 | 适配器 |
| --- | --- | --- |
| KiCad 原理图 | `.kicad_sch` | `kicad_sch` |
| LTspice | `.asc` | `ltspice` |

后续格式见[路线图](docs/DESIGN.md#roadmap)。第一阶段实现的是上表这两种。

### 快速开始

需要 Python 3.11 或更高版本。

```bash
pip install anygit
cd your-repo
anygit init
```

然后照常使用 Git：

```bash
git diff
git merge
```

`anygit init` 扫描工作区（跳过 `.git`）中的已知文件，写入 `.gitattributes`，并用 `git config --local` 只设置当前仓库的 Git 配置。目录还不是 Git 仓库时，`init` 会先执行 `git init`。再次运行会更新同一处属性和配置。

KiCad 或 LTspice 里的阻值修改会显示成语义行：

```text
R12 value 10k -> 4.7k
```

`.asc` 文件以 `Version 4` 开头或包含 `SYMATTR` 时，才会接上 LTspice 驱动。

### 仍由你掌握的部分

- Git 仍是你已经在用的界面：`git` 命令行、GitHub、GitLab 和 VS Code。
- 第一阶段保存的是工具自己的文件字节。`init` 不安装 clean 或 smudge 过滤器。textconv 只读，只用于显示差异。
- Anygit 读取你的文件；当 Git 调用合并驱动时，它才写回文件。它不修改 KiCad、LTspice 或任何其他应用程序，也不需要厂商插件或厂商许可。

### 命令

```text
anygit init [PATH]
anygit textconv FILE
anygit diff FILE_A FILE_B
anygit merge-driver --format FORMAT ANCESTOR CURRENT OTHER PATHNAME
anygit adapters
anygit new-adapter NAME
anygit test-adapter NAME
```

`anygit diff` 在没有变化时退出码为 0，有语义变化时为 1，用法或解析错误时为 2。`anygit merge-driver` 把合并结果写入 `CURRENT`。干净合并退出码为 0，报告冲突时为 1。发生冲突的字段在文件中保留 `ours` 一侧。`anygit new-adapter` 会写入骨架、测试和夹具。`anygit test-adapter` 运行一致性检查，失败时以非零状态退出。

适配器分层与路线图见 [docs/DESIGN.md](docs/DESIGN.md)。新增格式见 [CONTRIBUTING.md](CONTRIBUTING.md)。

### 法律说明

具有约束力的规则见 [LEGAL.md](LEGAL.md)（英文）。该文件不是法律意见。产品名称只用来描述文件格式。Anygit 与这些名称的权利人没有附属、认可或赞助关系。

### 许可证

Apache License 2.0。见 [LICENSE](LICENSE)。
