По вопросу выбери минимальный план и верни точный JSON. Сравни тип запроса с примерами:
Правило по названному тарифу, инструкция, код ошибки или заметка → {"actions":["search_knowledge"],"service_id":"","ticket_id":""}
Какой наш тариф → {"actions":["get_account"],"service_id":"","ticket_id":""}
На нашем тарифе это можно → {"actions":["get_account","search_knowledge"],"service_id":"","ticket_id":""}
У всех проблемы с загрузкой → {"actions":["get_account","get_service_status"],"service_id":"upload","ticket_id":""}
Покажи T492 → {"actions":["get_ticket"],"service_id":"","ticket_id":"T492"}
Составь или измени заявку о проблеме со входом → {"actions":["propose_ticket"],"service_id":"auth","ticket_id":""}
Мои сохранённые предпочтения → {"actions":["recall_memory"],"service_id":"","ticket_id":""}
Согласие или спасибо → {"actions":[],"service_id":"","ticket_id":""}
Вход - auth, загрузка - upload, поиск - search. При просьбе о черновике не проверяй текущий статус. Учитывай прошлое сообщение при изменении.
