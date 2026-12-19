#!/bin/bash
# AWS Lightsail 인스턴스를 만들 때 "시작 스크립트(Launch script)" 칸에 붙여넣으세요.
# 아래 비밀번호만 바꾸세요 (영문/숫자 8자 이상, 작은따옴표 ' 는 쓰지 마세요).
export JOURNAL_PASSWORD='여기에-로그인-비밀번호'
curl -fsSL https://raw.githubusercontent.com/teaung-cyber/gate-journal/main/deploy/install.sh | bash > /var/log/gate-journal-install.log 2>&1
