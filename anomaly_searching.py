import pandas as pd
import numpy as np
import csv

cols = [
    'ProcessInstanceId', 'EventId', 'EventIndex', 'EventType', 'ActivityId',
    'ActivityName', 'TaskId', 'Timestamp', 'UserId', 'Role', 'Status',
    'Result', 'RequestType', 'Amount', 'TemplateVersion'
]

# Загрузка
df = pd.read_csv('students.csv', names=cols, header=0, encoding='utf-8-sig')

# Приведение типов
df['Timestamp'] = pd.to_datetime(df['Timestamp'], utc=True).dt.tz_convert('Europe/Moscow') # UTC+3
df['EventIndex'] = pd.to_numeric(df['EventIndex'])
df['Amount'] = pd.to_numeric(df['Amount'], errors='coerce')

# Сортировка внутри процессов
df = df.sort_values(['ProcessInstanceId', 'EventIndex'])

anomalies = []

# Ожидаемые роли для этапов
expected_roles = {
    'Проверка заявки': 'specialist',
    'Согласование руководителем': 'manager',
    'Согласование бюджета': 'finance',
    'Проверка договора': 'legal',
    'Исполнение заявки': 'procurement',
    'Доработка заявки': 'requester'
}

print("Поиск аномалий...")

for pid, group in df.groupby('ProcessInstanceId'):
    group = group.sort_values('EventIndex')

    req_type = group['RequestType'].iloc[0]
    amount = group['Amount'].iloc[0]

    # Определяем финальный результат процесса (fulfilled, rejected и т.д.)
    results = group['Result'].dropna()
    final_result = results.iloc[-1] if not results.empty else None

    completed_tasks = group[group['EventType'] == 'task_completed']
    created_tasks = group[group['EventType'] == 'task_created'].set_index('TaskId')['Timestamp']

    # 1. Проверка ролей (Role Mismatch) и 2. Проверка времени (Слишком быстро / Отрицательное)
    for _, row in completed_tasks.iterrows():
        stage = row['ActivityName']
        role = row['Role']
        task_id = row['TaskId']

        # Нарушение роли
        if stage in expected_roles and role != expected_roles[stage]:
            anomalies.append({
                'ProcessInstanceId': pid,
                'AnomalyType': 'Нарушение ролевой модели',
                'Explanation': f"Этап '{stage}' закрыт пользователем с ролью '{role}', хотя ожидается '{expected_roles[stage]}'."
            })

        # Анализ длительности задачи
        if task_id in created_tasks.index:
            duration_sec = (row['Timestamp'] - created_tasks[task_id]).total_seconds()

            if duration_sec < 0:
                anomalies.append({
                    'ProcessInstanceId': pid,
                    'AnomalyType': 'Отрицательная длительность',
                    'Explanation': f"Задача '{stage}' закрыта на {abs(duration_sec):.0f} сек раньше, чем создана (TaskId: {task_id})."
                })
            # "Резиновая печать": согласование сложных этапов менее чем за 60 секунд
            elif duration_sec < 60 and stage in ['Согласование руководителем', 'Согласование бюджета',
                                                 'Проверка договора']:
                anomalies.append({
                    'ProcessInstanceId': pid,
                    'AnomalyType': 'Фиктивное согласование (Слишком быстро)',
                    'Explanation': f"Этап '{stage}' занял {duration_sec:.0f} сек, что физически невозможно для чтения и проверки заявки."
                })

    # 3. Пропуск обязательных этапов (только для УСПЕШНО завершенных заявок)
    if final_result == 'fulfilled':
        stages_present = set(group['ActivityName'].unique())

        if 'Согласование бюджета' not in stages_present:
            anomalies.append({
                'ProcessInstanceId': pid,
                'AnomalyType': 'Пропуск обязательного этапа',
                'Explanation': f"Успешная заявка на сумму {amount} завершена без этапа 'Согласование бюджета' (finance)."
            })
        if 'Исполнение заявки' not in stages_present:
            anomalies.append({
                'ProcessInstanceId': pid,
                'AnomalyType': 'Пропуск обязательного этапа',
                'Explanation': f"Успешная заявка завершена без этапа 'Исполнение заявки' (procurement)."
            })

        # Специфичное правило для договорных заявок
        if req_type == 'contract' and 'Проверка договора' not in stages_present:
            anomalies.append({
                'ProcessInstanceId': pid,
                'AnomalyType': 'Пропуск юридической проверки',
                'Explanation': f"Договорная заявка (contract) на сумму {amount} успешно завершена без участия юриста (legal)."
            })

# DataFrame
df_anomalies = pd.DataFrame(anomalies)

# Дубликаты
df_anomalies = df_anomalies.drop_duplicates()

print(f"\nНайдено потенциальных аномалий: {len(df_anomalies)}")
print("\nРаспределение по типам:")
print(df_anomalies['AnomalyType'].value_counts())

anomalies_behavior = []

# 1. Работа в нерабочее время. По условию: ПН-ПТ, 09:00–18:00.
df['dayofweek'] = df['Timestamp'].dt.dayofweek  # 0=ПН ... 6=ВС
df['hour'] = df['Timestamp'].dt.hour

# Фильтруем только закрытия задач живыми людьми (исключаем system и пустые роли)
human_tasks = df[(df['EventType'] == 'task_completed') &
                 (df['Role'] != 'system') &
                 (df['Role'].notna())]

for _, row in human_tasks.iterrows():
    is_weekend = row['dayofweek'] >= 5
    is_night = row['hour'] < 9 or row['hour'] >= 18

    if is_weekend or is_night:
        time_str = row['Timestamp'].strftime('%Y-%m-%d %H:%M')
        day_name = "выходной день" if is_weekend else "нерабочее время (ночь)"
        anomalies_behavior.append({
            'ProcessInstanceId': row['ProcessInstanceId'],
            'AnomalyType': 'Работа в нерабочее время',
            'Explanation': f"Этап '{row['ActivityName']}' закрыт пользователем с ролью '{row['Role']}' в {day_name} ({time_str}). Требует проверки: это сверхурочная работа или скомпрометированный аккаунт?"
        })

# 2. Множественные возвраты на доработку
returns = df[df['Result'] == 'return'].groupby('ProcessInstanceId').size()
multiple_returns = returns[returns >= 2]  # 2 и более возврата

for pid, count in multiple_returns.items():
    anomalies_behavior.append({
        'ProcessInstanceId': pid,
        'AnomalyType': 'Множественные возвраты',
        'Explanation': f"Заявка возвращалась на доработку {count} раз(а). Это указывает на систематические ошибки заявителя, нечеткие требования или предвзятость руководителя."
    })

# 3. Быстрое согласование крупных сумм
high_amount_threshold = df['Amount'].quantile(0.95)
processes_info = df.drop_duplicates(subset='ProcessInstanceId')[['ProcessInstanceId', 'Amount', 'RequestType']]

# urgent - срочные заявки, исключаем
high_amount_pids = processes_info[
    (processes_info['Amount'] >= high_amount_threshold) &
    (processes_info['RequestType'].isin(['standard', 'contract']))
    ]['ProcessInstanceId']

for pid in high_amount_pids:
    p_events = df[df['ProcessInstanceId'] == pid]
    start_time = p_events[p_events['EventType'] == 'process_started']['Timestamp'].min()
    end_time = p_events[p_events['EventType'] == 'process_completed']['Timestamp'].max()

    # Если процесс успешно завершен и занял меньше 24 часов
    if pd.notna(start_time) and pd.notna(end_time):
        duration_hours = (end_time - start_time).total_seconds() / 3600
        if duration_hours < 24:
            anomalies_behavior.append({
                'ProcessInstanceId': pid,
                'AnomalyType': 'Сверхбыстрое согласование крупной суммы',
                'Explanation': (f"Заявка типа '{p_events['RequestType'].iloc[0]}' на аномально высокую сумму "
                                f"({p_events['Amount'].iloc[0]:.2f} руб., топ-5%) прошла весь цикл и была "
                                f"завершена менее чем за 24 часа ({duration_hours:.1f} ч). Высокий риск сговора.")
            })

df_anomalies_all = pd.concat([df_anomalies, pd.DataFrame(anomalies_behavior)], ignore_index=True)

df_anomalies_all = df_anomalies_all.drop_duplicates()

print(f"\nИТОГО найдено аномалий (логические + поведенческие): {len(df_anomalies_all)}")
print("\nФинальное распределение по типам:")
print(df_anomalies_all['AnomalyType'].value_counts())

# Порядок этапов, события после завершения, целостность данных
extra = []
MANDATORY = {'Проверка заявки', 'Согласование руководителем',
             'Согласование бюджета', 'Проверка договора', 'Исполнение заявки'}

for pid, g in df.groupby('ProcessInstanceId'):
    g = g.sort_values('EventIndex')
    completed = g[g['EventType'] == 'task_completed']
    pc = g[g['EventType'] == 'process_completed']
    req_type = g['RequestType'].iloc[0]

    # События после завершения процесса
    if not pc.empty:
        pc_time = pc['Timestamp'].min()
        pc_idx = pc['EventIndex'].min()
        after = g[(g['EventIndex'] > pc_idx) | (g['Timestamp'] > pc_time)]
        after = after[after['EventType'] != 'process_completed']
        if not after.empty:
            ev = after.iloc[0]
            extra.append({
                'ProcessInstanceId': pid,
                'AnomalyType': 'События после завершения процесса',
                'Explanation': (f"Событие {ev['EventType']} '{ev['ActivityName']}' "
                                f"(EventIndex={int(ev['EventIndex'])}, {ev['Timestamp']:%d.%m.%Y %H:%M}) "
                                f"идет после process_completed — процесс изменен после финала.")
            })

    # Нарушение порядка обязательных этапов (по первым временам закрытия)
    ct = completed.groupby('ActivityName')['Timestamp'].min()
    def t(n): return ct.get(n, pd.NaT)
    check, mgr, bud, legal, exe = (t('Проверка заявки'), t('Согласование руководителем'),
                                   t('Согласование бюджета'), t('Проверка договора'),
                                   t('Исполнение заявки'))
    pairs = [('Проверка заявки', 'Согласование руководителем', check, mgr),
             ('Согласование руководителем', 'Согласование бюджета', mgr, bud),
             ('Согласование бюджета', 'Исполнение заявки', bud, exe)]
    if req_type == 'contract':
        pairs.append(('Проверка договора', 'Исполнение заявки', legal, exe))
    for a, b, ta, tb in pairs:
        if pd.notna(ta) and pd.notna(tb) and tb < ta:
            extra.append({
                'ProcessInstanceId': pid,
                'AnomalyType': 'Нарушение порядка этапов',
                'Explanation': (f"Этап '{b}' закрыт {tb:%d.%m.%Y %H:%M} РАНЬШЕ этапа '{a}' "
                                f"({ta:%d.%m.%Y %H:%M}); регламентный порядок: '{a}' → '{b}'.")
            })

    # Изменение суммы внутри одного процесса
    if g['Amount'].nunique() > 1:
        vals = ', '.join(f'{v:.2f}' for v in sorted(g['Amount'].unique()))
        extra.append({
            'ProcessInstanceId': pid,
            'AnomalyType': 'Изменение суммы внутри процесса',
            'Explanation': f"В событиях одной заявки фигурируют разные суммы: {vals}."
        })

    # Дубликаты закрытия одной задачи
    dup = completed.groupby('TaskId').size()
    for tid, cnt in dup[dup > 1].items():
        extra.append({
            'ProcessInstanceId': pid,
            'AnomalyType': 'Дубликат закрытия задачи',
            'Explanation': f"Задача TaskId={tid} имеет {cnt} события task_completed."
        })

    # Нарушение разделения полномочий (один пользователь на несовместимых этапах)
    human = completed[completed['Role'].notna() & (completed['Role'] != 'system')]
    for uid, stages_arr in human.groupby('UserId')['ActivityName'].unique().items():
        stages = set(stages_arr) & MANDATORY
        if len(stages) > 1:
            extra.append({
                'ProcessInstanceId': pid,
                'AnomalyType': 'Нарушение разделения полномочий',
                'Explanation': (f"Пользователь {uid} закрыл несколько несовместимых этапов: "
                                f"{', '.join(sorted(stages))}.")
            })

df_extra = pd.DataFrame(extra)
df_anomalies_all = pd.concat([df_anomalies, pd.DataFrame(anomalies_behavior), df_extra],
                             ignore_index=True)
df_anomalies_all = df_anomalies_all.drop_duplicates()

print(f"\nИТОГО: {len(df_anomalies_all)} строк")
print(df_anomalies_all['AnomalyType'].value_counts())

df_anomalies_all.to_csv('anomalies.csv', index=False, encoding='utf-8')

print("\nanomalies.csv сохранен")

# Подсчет возвратов для каждой заявки (проверка)
returns = df[df['Result'] == 'return'].groupby('ProcessInstanceId').size()

print("Распределение количества возвратов по заявкам:")
print(returns.value_counts().sort_index())

chk = pd.read_csv('anomalies.csv', encoding='utf-8')
print('Заголовки:', list(chk.columns))                      # 'ProcessInstanceId', 'AnomalyType', 'Explanation'
print('Строк:', len(chk))
print('Дубликаты строк:', chk.duplicated().sum())            # 0
print('Все ID существуют в журнале:',
      chk['ProcessInstanceId'].isin(df['ProcessInstanceId'].unique()).all()) # True
print('Пустых объяснений:', chk['Explanation'].isna().sum()) # 0