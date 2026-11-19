{
    'name': 'Purchase Custom',
    'version': '19.0.1.0.0',
    'category': 'Supply Chain/Purchase',
    'summary': 'Vendor compliance, license control, and approved purchase requests',
    'description': """
Adds vendor compliance data, colored vendor status, license expiry reminders,
purchaser labeling, and purchase-request references.

A store request is approved first. Available products are delivered with an
internal transfer. Out-of-stock products start a purchase approval, which
must contain those products and then creates the RFQ.
    """,
    'author': 'Top System Solutions Technologies PLC',
    'license': 'LGPL-3',
    'depends': [
        'base',
        'contacts',
        'mail',
        'purchase',
        'stock',
        'approvals',
        'approvals_purchase',
    ],
    'data': [
        'security/security.xml',
        'security/ir.model.access.csv',
        'data/ir_cron.xml',
        'data/approval_category_data.xml',
        'views/res_partner_views.xml',
        'views/purchase_order_views.xml',
        'views/approval_request_views.xml',
        'report/purchase_order_report.xml',
    ],
    'installable': True,
    'application': False,
}
