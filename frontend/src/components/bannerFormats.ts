import type { Formats } from "./dividendQuestion";
import { locale, money } from "./ui";

/* The words the dividend questions and the start-up banner share, in one
   module of their own: DividendQuestions exports a component, and a file that
   exports both a component and an object of functions defeats fast refresh. */

// A day in a sentence: the long form, which no reader takes for another day.
const longDate = (iso: string) =>
  new Date(iso + "T00:00:00").toLocaleDateString(locale, {
    day: "numeric",
    month: "long",
    year: "numeric",
  });

const perShare = new Intl.NumberFormat(locale, { maximumFractionDigits: 6 });

export const BANNER_FORMATS: Formats = {
  date: longDate,
  money: (amount, currency) => money(currency, "cents").format(amount),
  perShare: (amount, currency) => `${perShare.format(amount)} ${currency}`,
};
