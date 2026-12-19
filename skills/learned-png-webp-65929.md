---
name: PNG批量转WebP
description: 批量将PNG图片转换为WebP格式，保持画质并优化体积
tags: 图片处理, 批量转换, WebP
category: learned
source: 智谱 GLM (zhipu)
verified: false
triggers: 图片,webp,png,格式转换,压缩
---

# PNG批量转WebP

## 什么时候用
需要将大量PNG图片转换为WebP格式，同时保持画质并尽量减小文件体积时使用。

## 步骤
1. **安装cwebp工具**
   - Linux/Debian系统：
     ```bash
     sudo apt install webp
     ```
   - macOS系统（使用Homebrew）：
     ```bash
     brew install webp
     ```
   - Windows系统：从[官方页面](https://developers.google.com/speed/webp/docs/cwebp)下载`cwebp.exe`并添加到系统路径

2. **基本批量转换命令**
   - Linux/macOS系统：
     ```bash
     find . -type f -name "*.png" -exec cwebp -q 85 -m 6 -lossy -o "{}.webp" {} \;
     ```
   - Windows系统：
     ```cmd
     for /r %%f in (*.png) do cwebp -q 85 -m 6 -lossy -o "%%~nf.webp" "%%f"
     ```

3. **处理带透明通道的PNG**
   ```bash
   cwebp -q 85 -m 6 -alpha_q 80 -lossy -o output.webp input.png
   ```

4. **高级优化选项（进一步减小体积）**
   ```bash
   cwebp -q 75 -m 6 -low_memory -mt -pass 10 -size 50% -o output.webp input.png
   ```

5. **显示处理进度**
   ```bash
   find . -name "*.png" -exec cwebp -q 85 -m 6 -lossy -progress -o "{}.webp" {} \;
   ```

## 判断表
| 情况 | 推荐参数 | 说明 |
|------|---------|------|
| 一般图片转换 | `-q 85 -m 6 -lossy` | 平衡画质和体积，减少60%~70%体积 |
| 追求极致体积 | `-q 75 -m 6 -low_memory -mt -pass 10` | 可接受轻微画质损失，体积更小 |
| 带透明通道的PNG | `-q 85 -m 6 -alpha_q 80 -lossy` | 保持透明度质量 |
| 大批量文件处理 | `-q 85 -m 6 -lossy -low_memory` | 避免内存溢出 |
| 需要查看进度 | `-q 85 -m 6 -lossy -progress` | 显示转换进度 |

## 坑
1. **Windows命令中的变量引用**：必须使用`%%f`和`%%~nf`，不能省略`%`符号
2. **路径中的空格**：如果文件路径包含空格，需要用引号包裹，如`"%%f"`
3. **内存问题**：处理大量大文件时，务必添加`-low_memory`参数避免内存溢出
4. **透明度处理**：忘记`-alpha_q`参数会导致带透明通道的PNG转换后透明度质量下降
5. **输出文件名**：确保输出路径有写入权限，否则会报错