import csv
from io import StringIO


def demo_csv():
    stream = StringIO()
    writer = csv.writer(stream)
    writer.writerow(["order_id", "order_date", "category", "customer", "sales", "units"])
    categories = ["Books", "Electronics", "Home"]
    for index in range(36):
        month, offset = divmod(index, 6)
        category = categories[offset % 3]
        value = 25 + 5 * (offset % 3) + month + offset
        if index == 34:
            value = 475
        if index == 5:
            value = ""
        writer.writerow([index + 1, f"2026-{month + 1:02d}-{offset + 1:02d}", category,
                         f"Customer {offset % 4 + 1}", value, 1 + offset % 3])
    return stream.getvalue().encode("utf-8")

