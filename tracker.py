import os
import sys
import glob
import shutil
import requests
import pandas as pd

RATE_URL = "https://open.er-api.com/v6/latest/USD"

EARNING_TYPES = ['Fixed-price', 'Bonus']
KNOWN_TYPES = EARNING_TYPES + ['Service Fee', 'Connects', 'Payment']

REQUIRED_COLUMNS = [
    'Date', 'Transaction type', 'Amount $',
    'Current balance $', 'Client team', 'Description 2',
]


def _normalize_columns(df):
    """Strip BOM, strip whitespace, case-insensitive match to canonical names."""
    df = df.copy()
    df.columns = [str(c).lstrip("\ufeff").strip() for c in df.columns]

    lower_to_canonical = {c.lower(): c for c in REQUIRED_COLUMNS}
    rename_map = {
        col: lower_to_canonical[col.lower()]
        for col in df.columns
        if col.lower() in lower_to_canonical and col != lower_to_canonical[col.lower()]
    }
    if rename_map:
        df = df.rename(columns=rename_map)
    return df


def validate_columns(df):
    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(
            "This doesn't look like an Upwork transaction report. "
            "Missing columns: " + ", ".join(missing)
        )


def unknown_types(df):
    """Transaction types the app doesn't know how to count."""
    return sorted(set(df['Transaction type'].dropna()) - set(KNOWN_TYPES))


def get_rate(timeout=5):
    """Live USD->IDR rate. Raises RuntimeError if it can't be fetched."""
    try:
        response = requests.get(RATE_URL, timeout=timeout)
        response.raise_for_status()
        return float(response.json()["rates"]["IDR"])
    except (requests.RequestException, KeyError, ValueError) as e:
        raise RuntimeError("Could not fetch the USD to IDR rate") from e


def compute_totals(df):
    gross = df[df['Transaction type'].isin(EARNING_TYPES)]['Amount $'].sum()
    fees = df[df['Transaction type'] == 'Service Fee']['Amount $'].sum()
    connects = df[df['Transaction type'] == 'Connects']['Amount $'].sum()
    net = gross + fees + connects
    return {'gross': gross, 'fees': fees, 'connects': connects, 'net': net}


def get_current_balance(df):
    latest = df.sort_values('Date', ascending=False, kind='stable').iloc[0]
    return latest['Current balance $']


def top_clients(df, n=5):
    earnings = df[df['Transaction type'].isin(EARNING_TYPES)]
    clients = earnings.groupby('Client team')['Amount $'].sum()
    clients = clients.sort_values(ascending=False).head(n)
    return clients

def compute_roi_by_month(df):
    """Per-month connects spend, earnings, net, and earned-per-dollar-spent ROI."""
    connects_by_month = (
        df[df['Transaction type'] == 'Connects']
        .groupby(df['Date'].dt.to_period('M'))['Amount $']
        .sum()
        .abs()
    )
    earnings_by_month = (
        df[df['Transaction type'].isin(EARNING_TYPES)]
        .groupby(df['Date'].dt.to_period('M'))['Amount $']
        .sum()
    )

    result = pd.DataFrame({
        'Connects Spent': connects_by_month,
        'Earned': earnings_by_month,
    }).fillna(0.0)

    result['Net'] = result['Earned'] - result['Connects Spent']
    result['ROI'] = result.apply(
        lambda row: round(row['Earned'] / row['Connects Spent'], 2)
        if row['Connects Spent'] > 0
        else float('nan'),
        axis=1,
    )
    return result.sort_index()


def count_connects(df):
    """Total connects purchased (count of credits, from Description 2)."""
    connects_rows = df[df['Transaction type'] == 'Connects']
    total = (
        connects_rows['Description 2']
        .astype(str)
        .str.extract(r'^(\d+)')[0]
        .astype(float)
        .sum()
    )
    return int(total)


def compute_roi_by_month(df):
    """Per-month connects spend, earnings, net, and earned-per-dollar-spent ROI."""
    connects_by_month = (
        df[df['Transaction type'] == 'Connects']
        .groupby(df['Date'].dt.to_period('M'))['Amount $']
        .sum()
        .abs()
    )
    earnings_by_month = (
        df[df['Transaction type'].isin(EARNING_TYPES)]
        .groupby(df['Date'].dt.to_period('M'))['Amount $']
        .sum()
    )

    result = pd.DataFrame({
        'Connects Spent': connects_by_month,
        'Earned': earnings_by_month,
    }).fillna(0.0)

    result['Net'] = result['Earned'] - result['Connects Spent']
    result['ROI'] = result.apply(
        lambda row: round(row['Earned'] / row['Connects Spent'], 2)
        if row['Connects Spent'] > 0
        else float('nan'),
        axis=1,
    )
    return result.sort_index()


def compute_tax_umkm(gross_idr):
    exempt = 500_000_000
    taxable = max(0, gross_idr - exempt)
    return taxable * 0.005


def compute_tax_nppn(gross_idr, ptkp=54_000_000, nppn_ratio=0.5):
    net_income = gross_idr * nppn_ratio
    taxable = max(0, net_income - ptkp)

    brackets = [
        (60_000_000, 0.05),
        (250_000_000, 0.15),
        (500_000_000, 0.25),
        (5_000_000_000, 0.30),
        (float('inf'), 0.35),
    ]

    tax = 0
    lower = 0
    for upper, rate in brackets:
        if taxable <= lower:
            break
        layer = min(taxable, upper) - lower
        tax += layer * rate
        lower = upper

    return tax


def compare_tax_schemes(gross_idr):
    umkm = compute_tax_umkm(gross_idr)
    nppn = compute_tax_nppn(gross_idr)
    return {
        'umkm': umkm,
        'nppn': nppn,
        'cheaper': 'umkm' if umkm <= nppn else 'nppn',
    }


def save_summary(totals, rate, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write("Uanglancer Summary\n")
        f.write("=" * 30 + "\n\n")
        f.write(f"Gross:    ${totals['gross']:.2f}  (Rp {totals['gross'] * rate:,.0f})\n")
        f.write(f"Fees:     ${totals['fees']:.2f}  (Rp {totals['fees'] * rate:,.0f})\n")
        f.write(f"Connects: ${totals['connects']:.2f}  (Rp {totals['connects'] * rate:,.0f})\n")
        f.write(f"Net:      ${totals['net']:.2f}  (Rp {totals['net'] * rate:,.0f})\n")


def find_csvs(script_dir):
    downloads_dir = os.path.expanduser("~/Downloads")
    data_dir = os.path.join(script_dir, "data")
    os.makedirs(data_dir, exist_ok=True)

    for src in glob.glob(os.path.join(downloads_dir, "*transaction_report.csv")):
        dest = os.path.join(data_dir, os.path.basename(src))
        if not os.path.exists(dest):
            shutil.copy2(src, dest)

    paths = sorted(glob.glob(os.path.join(data_dir, "*transaction_report.csv")))
    if not paths:
        sys.exit("No report found anywhere. Export from Upwork first.")
    return paths


def load_csv(path_or_buffer):
    """Load a transaction report CSV (path or file-like object)."""
    df = pd.read_csv(path_or_buffer, encoding="utf-8-sig")
    df = _normalize_columns(df)
    validate_columns(df)
    df['Date'] = pd.to_datetime(df['Date'])
    return df


def load_all(paths):
    frames = [load_csv(p) for p in paths]
    df = pd.concat(frames, ignore_index=True)
    return df.drop_duplicates(subset=['Transaction ID', 'Transaction type', 'Ref ID'])


def main():
    script_dir = os.path.dirname(os.path.abspath(__file__))

    df = load_all(find_csvs(script_dir))
    print(f"Loaded {len(df)} rows and {len(df.columns)} columns")

    odd = unknown_types(df)
    if odd:
        print(f"WARNING: these transaction types are not counted: {', '.join(odd)}")

    totals = compute_totals(df)
    try:
        rate = get_rate()
    except RuntimeError:
        rate = float(input("Couldn't fetch the live rate. Enter USD->IDR: "))

    print(f"Gross:    ${totals['gross']:.2f}")
    print(f"Fees:     ${totals['fees']:.2f}")
    print(f"Connects: ${totals['connects']:.2f}")
    print(f"Net:      ${totals['net']:.2f}")

    print(f"\nRate: 1 USD = {rate:,.2f} IDR")

    print(f"\n--- Summary in IDR ---")
    print(f"Gross:    Rp {totals['gross'] * rate:,.0f}")
    print(f"Fees:     Rp {totals['fees'] * rate:,.0f}")
    print(f"Connects: Rp {totals['connects'] * rate:,.0f}")
    print(f"Net:      Rp {totals['net'] * rate:,.0f}")

    output_path = os.path.join(script_dir, "output", "summary.txt")
    save_summary(totals, rate, output_path)
    print(f"\nSaved summary to {output_path}")

    non_payments = df[df['Transaction type'] != 'Payment']
    monthly = non_payments.groupby(non_payments['Date'].dt.to_period('M'))['Amount $'].sum()
    print("\n--- By Month ---")
    for month, amount in monthly.items():
        print(f"{month}:  ${amount:>8.2f}")

    gross_idr = totals['gross'] * rate
    schemes = compare_tax_schemes(gross_idr)

    print(f"\n--- Tax Estimate ---")
    print(f"Gross revenue:   Rp {gross_idr:,.0f}")
    print(f"UMKM 0.5%:       Rp {schemes['umkm']:,.0f}")
    print(f"NPPN + brackets: Rp {schemes['nppn']:,.0f}")
    print(f"Cheaper:         {schemes['cheaper'].upper()}")


if __name__ == "__main__":
    main()