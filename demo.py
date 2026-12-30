"""Synthetic three-story demonstration. Quantities and prices are illustrative."""
import csv
import io

DEMO_RATES = b"26\n15\n18\n18\n14\n14\n160\n260\n200\n140\n100\n4\n4\n3\n3\n3\n2\n2\n1\n75\n55\n4\n40\n10000\n8\n"


def demo_files(items):
    files = {"area.csv": b"1,2,3\n250,500,750\n"}
    quantities = [1150,120,90,20,145,30,7,8,4,16,4,8,4,16,4,8,4,16,4,24,40,32]
    for story in range(1,4):
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["Example bill of materials"])
        writer.writerow(["ITEM","LIST","QTY","UNIT"])
        for (code,name,unit),quantity in zip(items[:-1],quantities,strict=True):
            writer.writerow([code,name,quantity*story,unit])
        files[f"{story}-bom.csv"] = buf.getvalue().encode()
    return files
