#!/bin/bash
# 迪拜搬迁周报微信推送（每周一 12:15 CST）；生成过期/缺失必须显式告警，不再静默。
F=/www/wwwroot/kid/data/reloc/digest_latest.txt
J=/www/wwwroot/kid/data/reloc/digest_latest.json
if [ ! -s "$F" ] || [ ! -s "$J" ]; then
  echo "⚠️ 迪拜搬迁工作台：digest缺失，周报未生成。请查看 /reloc/ 健康状态。"
  exit 0
fi
START=$(date -d 'last monday' +%s 2>/dev/null || date +%s)
MT=$(stat -c %Y "$F")
if [ "$MT" -lt "$START" ]; then
  echo "⚠️ 迪拜搬迁工作台：本周周报未生成（最后更新 $(date -d "@$MT" '+%F %T')），请检查定时器。"
  exit 0
fi
cat "$F"
