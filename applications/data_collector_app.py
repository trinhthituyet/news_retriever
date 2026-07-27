import os, sys
from datetime import datetime, timedelta
from dotenv import load_dotenv

sys.path.insert(0, os.path.abspath("."))
print(os.path.abspath("."))
load_dotenv(override=True)

from core_components.data_collector_core import DataCollector
from core_components.data_collector_db import DataCollectorDB


class DataCollectorApp:
    def __init__(self, url):
        self.collector_db = DataCollectorDB(url)

    def get_last_retrieve_day_from_file(self):
        if not os.path.exists('config.txt'):
            last_day = "0000-00-00"
            with open('config.txt', 'w') as file:
                file.write(f'LAST_DAY_RETRIEVED={last_day}\n')
            return last_day

        with open('config.txt', 'r') as file:
            lines = file.readlines()

        for line in lines:
            if line.startswith('LAST_DAY_RETRIEVED'):
                last_day = line.strip().split('=')[1]
                return last_day

        last_day = "0000-00-00"
        with open('config.txt', 'a') as file:
            file.write(f'LAST_DAY_RETRIEVED={last_day}\n')
        return last_day


    def update_last_retrieve_day_to_file(self, last_day):
        if not os.path.exists('config.txt'):
            with open('config.txt', 'w') as file:
                file.write(f'LAST_DAY_RETRIEVED={last_day}\n')
            return

        with open('config.txt', 'r') as file:
            lines = file.readlines()

        found = False
        for i, line in enumerate(lines):
            if line.startswith('LAST_DAY_RETRIEVED'):
                #lines[i] = re.sub(r'LAST_DAY_RETRIEVED=\d{4}-\d{2}-\d{2}', f'LAST_DAY_RETRIEVED={last_day}', line)
                lines[i] = f'LAST_DAY_RETRIEVED={last_day}\n'
                found = True

        if not found:
            if lines and not lines[-1].endswith('\n'):
                lines[-1] = lines[-1] + '\n'
            lines.append(f'LAST_DAY_RETRIEVED={last_day}\n')

        with open('config.txt', 'w') as file:
            file.writelines(lines)


    def collect_data(self):
        api_key = os.environ.get('NEWS_API_KEY', '')
        last_date = self.get_last_retrieve_day_from_file()
        current_datetime = datetime.now()  - timedelta(days=1)
        #print("current datetime: ", current_datetime)
        data_collector = DataCollector(api_key=api_key)
        status1, source_ids = data_collector.get_list_of_sources(language='en', country='us')
        print("source_ids: ", source_ids)
        if status1 == 'error':
            return
        print(f'last day: {last_date}')
        status, data = data_collector.retrieve_data(from_date=last_date, source_list=source_ids)
        if status == 'ok':
            #print(data)
            self.collector_db.save_articles(data)
            current_datetime_str = current_datetime.isoformat()
            #os.environ['LAST_DAY_RETRIVED'] = current_datetime_str
            self.update_last_retrieve_day_to_file(current_datetime_str)
            print('Collecting data successfully!')
        else:
            print('Error when collecting data!')

    def search_text_on_title(self, text):
        res = self.collector_db.search_article_title(text)
        print(res)

app = DataCollectorApp("http://localhost:9200")

if __name__ == "__main__":
    app.collect_data()
    #app.search_text_on_title("Kamala")