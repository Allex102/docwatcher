"""Fixed retrieval corpus and binary relevance judgments, independent of generation."""

from collections.abc import Hashable, Iterable
from io import BytesIO
from statistics import mean

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from docwatcher.evaluation.metrics import Scores, score_at_k
from tests.support.rag_quality import DOCUMENTS


def score_at_five[K: Hashable](ranked: Iterable[K], relevant: set[K]) -> Scores:
    return score_at_k(ranked, relevant, 5)


def report(scores: list[Scores]) -> str:
    return (
        f"Recall@5={mean(s.recall for s in scores):.1%}  "
        f"Precision@5={mean(s.precision for s in scores):.1%}  "
        f"MRR@5={mean(s.reciprocal_rank for s in scores):.3f}  "
        f"nDCG@5={mean(s.ndcg for s in scores):.3f}"
    )


def _pdf(lines: list[str]) -> bytes:
    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    for line in lines:
        page = writer.add_blank_page(620, 400)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 11 Tf 20 300 Td ({line}) Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = stream
    data = BytesIO()
    writer.write(data)
    return data.getvalue()


def corpus() -> dict[str, bytes]:
    docs = {
        "vacation.txt": DOCUMENTS["vacation.txt"],
        "bonus.txt": DOCUMENTS["bonus.txt"],
        "security.txt": DOCUMENTS["security.txt"],
        "intern.txt": "В компании Альтаир стажёры получают учебный отпуск на 14 дней.",
        "north.txt": "Дополнительный отпуск для северного филиала Альтаира длится 24 дня.",
        "unpaid.txt": "Отпуск без сохранения зарплаты согласовывается с руководителем.",
        "transfer.txt": "Перенос отпуска на следующий год требует отдельного заявления.",
        "sales.txt": "Ежемесячная премия отдела продаж составляет 11% от оклада.",
        "annual.txt": "Годовая премия за инновации составляет 27% от оклада.",
        "mentor.txt": "Разовая премия наставникам за обучение стажёров составляет 18% от оклада.",
        "archive.txt": "Приказ АЛТ-741. Срок хранения договоров аренды составляет 6 лет.",
        "archive_old.txt": "Приказ АЛТ-714. Срок хранения договоров поставки составляет 8 лет.",
        "archive_hr.txt": "Приказ АЛТ-742. Кадровые договоры хранятся 50 лет.",
        "backup.txt": "Резервные копии почты хранятся 40 дней в удалённом хранилище.",
        "logs.txt": "Журнал доступа к почтовому серверу хранится 90 дней.",
        "recovery.txt": "Восстановление пароля возможно по одноразовому коду из приложения.",
        "vpn.txt": "Для подключения к VPN сотрудник получает сертификат на 180 дней.",
        "badge.txt": "При потере пропуска сотрудник должен обратиться в бюро пропусков.",
        "guests.txt": "Пропуск для посетителей на один день оформляют на стойке регистрации.",
        "travel.txt": "Суточные при командировках по России составляют 3200 рублей.",
        "foreign.txt": "Суточные при зарубежных командировках составляют 85 евро.",
        "tickets.txt": "Возврат билетов при отмене командировки оформляет бухгалтерия.",
    }
    return {
        **{name: body.encode() for name, body in docs.items()},
        "ops.pdf": _pdf(
            [
                "OPS-401 Data center maintenance schedule.",
                "OPS-402 Database recovery window is 6 hours.",
                "OPS-403 Service desk support is available 24 hours.",
            ]
        ),
        "ops_old.pdf": _pdf(
            [
                "OPS-411 Database migration window is 4 hours.",
                "OPS-412 Network recovery window is 2 hours.",
                "OPS-413 Data center cooling system maintenance.",
            ]
        ),
    }


# A PDF hit is relevant only on the annotated page. Text documents have no page number.
type SourceKey = tuple[str, int | None]
QUERIES: dict[str, set[SourceKey]] = {
    "Сколько дней составляет ежегодный оплачиваемый отпуск в компании Альтаир?": {
        ("vacation.txt", None)
    },
    "Какой размер ежеквартальной премии?": {("bonus.txt", None)},
    "Кто согласовывает премии?": {("bonus.txt", None)},
    "Как восстановить забытый пароль?": {("recovery.txt", None)},
    "Куда обращаться, если потерял пропуск?": {("badge.txt", None)},
    "Приказ АЛТ-741": {("archive.txt", None)},
    "Срок хранения договоров поставки": {("archive_old.txt", None)},
    "Срок хранения резервных копий почты": {("backup.txt", None)},
    "OPS-402": {("ops.pdf", 2)},
    "Network recovery window": {("ops_old.pdf", 2)},
    "Суточные при командировках": {("travel.txt", None), ("foreign.txt", None)},
    "Отпуск": {
        (f"{name}.txt", None) for name in ("vacation", "intern", "north", "unpaid", "transfer")
    },
}
