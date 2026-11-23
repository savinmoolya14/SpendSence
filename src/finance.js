/** Shared money semantics for browser-local transactions. Older saved rows are expenses. */
export const isIncome = transaction => transaction?.direction === 'income';
export const expenseTransactions = rows => rows.filter(row => !isIncome(row));
export const incomeTransactions = rows => rows.filter(isIncome);
export const totalAmount = rows => rows.reduce((sum, row) => sum + (Number(row.amount) || 0), 0);
export const financeTotals = rows => {
  const income = totalAmount(incomeTransactions(rows));
  const expenses = totalAmount(expenseTransactions(rows));
  return { income, expenses, net: income - expenses };
};

